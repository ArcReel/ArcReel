const env = process.env;
const notarize = Boolean(
  (env.APPLE_API_KEY && env.APPLE_API_KEY_ID && env.APPLE_API_ISSUER) ||
  (env.APPLE_ID && env.APPLE_APP_SPECIFIC_PASSWORD && env.APPLE_TEAM_ID),
);

module.exports = {
  appId: "com.arcreel.desktop",
  productName: "ArcReel",
  executableName: "ArcReel",
  directories: { buildResources: "build", output: "dist" },
  // electron-builder automatically adds production dependencies.
  files: ["out/**", "package.json"],
  extraResources: [
    {
      from: env.ARCREEL_DESKTOP_RUNTIME_DIR || "staging/runtime",
      to: "runtime",
    },
  ],
  npmRebuild: false,
  afterPack: require("./scripts/afterpack.cjs"),
  publish: [
    {
      provider: "generic",
      url: env.ARCREEL_UPDATE_URL || "https://download.arc-reel.com/arcreel/",
    },
  ],
  mac: {
    target: [
      { target: "dmg", arch: ["arm64"] },
      { target: "zip", arch: ["arm64"] },
    ],
    artifactName: "ArcReel-${version}-${arch}-mac.${ext}",
    category: "public.app-category.video",
    icon: "build/icon.icns",
    entitlements: "build/entitlements.mac.plist",
    entitlementsInherit: "build/entitlements.mac.plist",
    identity: env.MACOS_IDENTITY || "-",
    hardenedRuntime: Boolean(env.MACOS_IDENTITY),
    gatekeeperAssess: false,
    notarize,
    signIgnore: ["\\.py[ic]?$", "/[^/]+\\.dist-info/"],
    extendInfo: {
      NSDocumentsFolderUsageDescription:
        "ArcReel accesses your project files in Documents.",
      NSDownloadsFolderUsageDescription:
        "ArcReel saves exported files to Downloads.",
    },
  },
  dmg: { artifactName: "ArcReel-${version}-${arch}.${ext}" },
  win: {
    executableName: "ArcReel",
    icon: "build/icon.ico",
    target: [{ target: "nsis", arch: ["x64"] }],
    signExecutable: false,
  },
  nsis: {
    oneClick: false,
    perMachine: false,
    allowToChangeInstallationDirectory: true,
    artifactName: "ArcReel-${version}-x64-setup.${ext}",
    shortcutName: "${productName}",
    uninstallDisplayName: "${productName}",
    createDesktopShortcut: "always",
    installerIcon: "build/icon.ico",
    uninstallerIcon: "build/icon.ico",
    include: "build/installer.nsh",
  },
};
