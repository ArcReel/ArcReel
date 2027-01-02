import { expect, it } from "vitest";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { locateRuntime } from "../runtime-locator";
it("uses the checkout only in development and checks the bundled target", ({
  onTestFinished,
}) => {
  const repo = mkdtempSync(join(tmpdir(), "runtime-"));
  onTestFinished(() => rmSync(repo, { recursive: true, force: true }));
  const root = join(repo, "runtime");
  const windows = process.platform === "win32";
  expect(locateRuntime(repo, repo)).toMatchObject({
    cwd: repo,
    entry: join(repo, "server/desktop_entry.py"),
    python: join(
      repo,
      windows ? ".venv/Scripts/python.exe" : ".venv/bin/python",
    ),
  });
  expect(() => locateRuntime(repo, repo, undefined, true)).toThrow(
    /runtime-manifest/,
  );
  mkdirSync(root);
  const manifest = join(root, "runtime-manifest.json");
  writeFileSync(manifest, "{");
  expect(() => locateRuntime(repo, repo, root)).toThrow(
    /Invalid runtime-manifest\.json/,
  );
  writeFileSync(manifest, JSON.stringify({ target: "other" }));
  expect(() => locateRuntime(repo, repo, root)).toThrow(
    /Invalid runtime target/,
  );
  writeFileSync(
    manifest,
    JSON.stringify({ target: process.platform + "-" + process.arch }),
  );
  const runtime = locateRuntime(repo, repo, undefined, true);
  expect(runtime).toEqual({
    cwd: join(root, "backend"),
    entry: join(root, "backend/server/desktop_entry.py"),
    python: join(root, windows ? "python/python.exe" : "python/bin/python3"),
    piExe: join(root, windows ? "pi/pi.exe" : "pi/pi"),
  });
  expect(locateRuntime(repo, root, root)).toEqual(runtime);
});
