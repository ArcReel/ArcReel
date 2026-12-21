import { posix, win32 } from "node:path";

export function defaultDataDir(
  platform: string,
  home: string,
  env: NodeJS.ProcessEnv,
) {
  return platform === "win32"
    ? win32.join(
        env.LOCALAPPDATA || win32.join(home, "AppData", "Local"),
        "ArcReel",
        "data",
      )
    : posix.join(home, "Library", "Application Support", "ArcReel", "data");
}
export function isOneDrivePath(
  targetPath: string,
  env: NodeJS.ProcessEnv = {},
) {
  const normalize = (s: string) => win32.resolve(s).toLowerCase();
  const target = normalize(targetPath);
  return (
    /(?:^|\\)onedrive(?: - [^\\]+)?(?:\\|$)/.test(target) ||
    Object.entries(env).some(([name, root]) => {
      if (!/^onedrive(?:commercial|consumer)?$/i.test(name) || !root)
        return false;
      const base = normalize(root);
      return target === base || target.startsWith(base + "\\");
    })
  );
}
