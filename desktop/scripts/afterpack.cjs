const { execFileSync, spawnSync } = require("node:child_process");
const {
  copyFileSync,
  cpSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} = require("node:fs");
const { tmpdir } = require("node:os");
const { join } = require("node:path");

function compileIcon(contents) {
  const version = spawnSync("xcodebuild", ["-version"], { encoding: "utf8" });
  if (!(Number(version.stdout?.match(/Xcode (\d+)/)?.[1]) >= 26)) {
    console.log("Xcode 26 unavailable, keeping the ICNS icon");
    return;
  }
  const temp = mkdtempSync(join(tmpdir(), "arcreel-icon-"));
  try {
    const source = join(temp, "AppIcon.icon");
    cpSync(join(__dirname, "../build/icon.icon"), source, { recursive: true });
    execFileSync("xcrun", [
      "actool",
      "--compile",
      temp,
      "--platform",
      "macosx",
      "--target-device",
      "mac",
      "--minimum-deployment-target",
      "12.0",
      "--app-icon",
      "AppIcon",
      "--output-partial-info-plist",
      join(temp, "partial.plist"),
      source,
    ]);
    copyFileSync(
      join(temp, "Assets.car"),
      join(contents, "Resources/Assets.car"),
    );
    execFileSync("plutil", [
      "-replace",
      "CFBundleIconName",
      "-string",
      "AppIcon",
      join(contents, "Info.plist"),
    ]);
  } finally {
    rmSync(temp, { recursive: true, force: true });
  }
}

// Electron 42 ships DPI settings but no longPathAware. Preserve the rest of RT_MANIFEST.
function enableLongPaths(path) {
  const { NtExecutable, NtExecutableResource } = require("resedit");
  const exe = NtExecutable.from(readFileSync(path), { ignoreCert: true });
  const resources = NtExecutableResource.from(exe);
  const manifest = resources.entries.find(
    ({ type, id }) => type === 24 && id === 1,
  );
  if (!manifest) throw Error("ArcReel.exe missing RT_MANIFEST");
  const xml = Buffer.from(manifest.bin).toString("utf8");
  const setting =
    '<longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware>';
  const updated = xml.includes("<longPathAware")
    ? xml.replace(/<longPathAware\b[^>]*>.*?<\/longPathAware>/s, setting)
    : xml.replace(
        "</asmv3:windowsSettings>",
        setting + "</asmv3:windowsSettings>",
      );
  if (!updated.includes(setting)) throw Error("Unexpected Windows manifest");
  if (updated === xml) return;
  manifest.bin = new TextEncoder().encode(updated).buffer;
  resources.outputResource(exe);
  writeFileSync(path, Buffer.from(exe.generate()));
}

module.exports = async ({ electronPlatformName, appOutDir }) => {
  if (electronPlatformName === "darwin")
    compileIcon(join(appOutDir, "ArcReel.app/Contents"));
  if (electronPlatformName === "win32")
    enableLongPaths(join(appOutDir, "ArcReel.exe"));
};
