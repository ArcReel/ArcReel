import { createHash } from "node:crypto";
import {
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import pkg from "../../../package.json";
import {
  verify,
  dmg,
  installer,
} from "../../../scripts/verify-packaged-artifacts.mjs";

let dist: string;
beforeEach(() => {
  vi.stubEnv("ARCREEL_UPDATE_URL", undefined);
  dist = mkdtempSync(join(tmpdir(), "arcreel-guards-"));
});
afterEach(() => {
  vi.unstubAllEnvs();
  rmSync(dist, { recursive: true, force: true });
});

function fixture(platform: "darwin" | "win32") {
  const mac = platform === "darwin";
  const resources = join(
    dist,
    mac ? "mac-arm64/ArcReel.app/Contents/Resources" : "win-unpacked/resources",
  );
  mkdirSync(join(resources, "runtime"), { recursive: true });
  const runtime = join(resources, "runtime/runtime-manifest.json");
  const manifest = {
    target: mac ? "darwin-arm64" : "win32-x64",
    file_count: 16000,
    frontend: true,
  };
  writeFileSync(runtime, JSON.stringify(manifest));
  writeFileSync(
    join(resources, "app-update.yml"),
    "provider: generic\nurl: https://download.arc-reel.com/arcreel/\n",
  );
  const exe = join(dist, "win-unpacked/ArcReel.exe");
  if (mac) writeFileSync(join(dist, dmg), "dmg");
  else
    writeFileSync(
      exe,
      'MZ<assembly xmlns="test"><longPathAware xmlns="test">true</longPathAware></assembly>',
    );
  const url = mac ? `ArcReel-${pkg.version}-arm64-mac.zip` : installer;
  writeFileSync(join(dist, url), "artifact");
  if (!mac) writeFileSync(join(dist, installer + ".blockmap"), "blocks");
  const sha512 = createHash("sha512").update("artifact").digest("base64");
  const metadata = join(dist, mac ? "latest-mac.yml" : "latest.yml");
  const latest = { version: pkg.version, files: [{ url, sha512 }] };
  writeFileSync(metadata, JSON.stringify(latest));
  return { exe, metadata, latest, runtime, manifest };
}

it.each(["darwin", "win32"] as const)(
  "accepts valid %s updates",
  async (platform) => {
    fixture(platform);
    await verify(dist, platform);
  },
);
it("rejects even an empty publisherName for unsigned Windows updates", async () => {
  const { metadata, latest } = fixture("win32");
  writeFileSync(metadata, JSON.stringify({ ...latest, publisherName: [] }));
  await expect(verify(dist, "win32")).rejects.toThrow(/publisherName/);
});
it("requires the Squirrel.Mac zip in the feed", async () => {
  const { metadata, latest } = fixture("darwin");
  latest.files[0].url = dmg;
  writeFileSync(metadata, JSON.stringify(latest));
  await expect(verify(dist, "darwin")).rejects.toThrow(/zip/);
});
it("requires a block map for Windows differential updates", async () => {
  fixture("win32");
  rmSync(join(dist, installer + ".blockmap"));
  await expect(verify(dist, "win32")).rejects.toThrow(/blockmap/);
});
it("rejects stale artifact hashes", async () => {
  fixture("win32");
  writeFileSync(join(dist, installer), "changed");
  await expect(verify(dist, "win32")).rejects.toThrow(/sha512/);
});
it("rejects a mismatched runtime", async () => {
  const { runtime, manifest } = fixture("darwin");
  writeFileSync(runtime, JSON.stringify({ ...manifest, target: "win32-x64" }));
  await expect(verify(dist, "darwin")).rejects.toThrow(/target/);
});
it("rejects an over-budget runtime", async () => {
  const { runtime, manifest } = fixture("win32");
  writeFileSync(runtime, JSON.stringify({ ...manifest, file_count: 16001 }));
  await expect(verify(dist, "win32")).rejects.toThrow(/file_count/);
});
it("requires longPathAware inside the manifest", async () => {
  const { exe } = fixture("win32");
  writeFileSync(
    exe,
    'MZ<assembly xmlns="test"></assembly><longPathAware>true</longPathAware>',
  );
  await expect(verify(dist, "win32")).rejects.toThrow(/longPathAware/);
});

it("stages Windows NSIS extraction on the target volume and shows progress on auto-update", () => {
  const require = createRequire(import.meta.url);
  const appBuilderRoot = dirname(
    require.resolve("app-builder-lib/package.json"),
  );
  const extractNsh = readFileSync(
    join(appBuilderRoot, "templates/nsis/include/extractAppPackage.nsh"),
    "utf8",
  );
  expect(extractNsh).not.toContain("$PLUGINSDIR\\7z-out");
  expect(extractNsh).toContain('SetOutPath "$OUTDIR\\_s"');
  expect(extractNsh).toContain(
    'Rename "$OUTDIR\\_s\\${APP_EXECUTABLE_FILENAME}" "$OUTDIR\\_app.tmp"',
  );
  expect(extractNsh).toContain(
    'Rename "$OUTDIR\\_s\\resources" "$OUTDIR\\resources"',
  );
  expect(extractNsh).toContain(
    'Rename "$OUTDIR\\_app.tmp" "$OUTDIR\\${APP_EXECUTABLE_FILENAME}"',
  );
  // Publish resources before placing the executable in its final path.
  expect(extractNsh.indexOf('Rename "$OUTDIR\\_s\\resources"')).toBeLessThan(
    extractNsh.indexOf('Rename "$OUTDIR\\_app.tmp"'),
  );

  const installerNsh = readFileSync(
    join(import.meta.dirname, "../../../build/installer.nsh"),
    "utf8",
  );
  expect(installerNsh).toContain("!ifndef BUILD_UNINSTALLER");
  expect(installerNsh).not.toContain("SetSilent");
  expect(installerNsh).toContain("!macro customInstallMode");
  expect(installerNsh).toContain("!macro customInstall");
  expect(installerNsh).toContain(
    '${StdUtils.ExecShellAsUser} $0 "$launchLink" "open" "--updated"',
  );
  // Never expand StartApp twice (common.nsh declares a global variable inside it).
  expect(installerNsh).not.toMatch(/!insertmacro\s+(?:do)?StartApp\b/i);
});
