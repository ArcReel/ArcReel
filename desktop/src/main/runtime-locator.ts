import { existsSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";

export interface Runtime {
  python: string;
  entry: string;
  cwd: string;
  piExe?: string;
}
export function locateRuntime(
  repo: string,
  resources: string,
  override?: string,
  packaged = false,
): Runtime {
  const windows = process.platform === "win32";
  const root = resolve(override || join(resources, "runtime"));
  const manifest = join(root, "runtime-manifest.json");
  if (override || packaged || existsSync(manifest)) {
    const raw = readFileSync(manifest, "utf8");
    let target: unknown;
    try {
      target = JSON.parse(raw)?.target;
    } catch (error) {
      throw Error("Invalid runtime-manifest.json: " + String(error));
    }
    if (target !== process.platform + "-" + process.arch)
      throw Error("Invalid runtime target: " + String(target));
    const cwd = join(root, "backend");
    return {
      cwd,
      python: join(root, windows ? "python/python.exe" : "python/bin/python3"),
      entry: join(cwd, "server/desktop_entry.py"),
      piExe: join(root, windows ? "pi/pi.exe" : "pi/pi"),
    };
  }
  const piExe = join(repo, ".venv", windows ? "Scripts/pi.exe" : "bin/pi");
  return {
    cwd: repo,
    python: join(repo, ".venv", windows ? "Scripts/python.exe" : "bin/python"),
    entry: join(repo, "server/desktop_entry.py"),
    piExe: existsSync(piExe) ? piExe : undefined,
  };
}
