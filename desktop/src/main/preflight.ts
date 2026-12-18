import { mkdirSync, statSync, writeFileSync, unlinkSync } from "node:fs";
import { join } from "node:path";
import { isOneDrivePath } from "./paths";
import type { Runtime } from "./runtime-locator";

export interface PreflightResult {
  hardFailure: string | null;
  warnings: string[];
}
function isFile(path: string) {
  try {
    return statSync(path).isFile();
  } catch {
    return false;
  }
}
export function preflight(
  runtime: Runtime,
  dataDir: string,
  env: NodeJS.ProcessEnv = {},
): PreflightResult {
  const warnings: string[] = [];
  if (isOneDrivePath(dataDir, env)) warnings.push("OneDrive: " + dataDir);
  if (runtime.piExe && !isFile(runtime.piExe))
    warnings.push("Missing pi: " + runtime.piExe);
  for (const file of [runtime.python, runtime.entry]) {
    if (!isFile(file))
      return { hardFailure: "Missing runtime file: " + file, warnings };
  }
  const probe = join(dataDir, ".arcreel-write-probe");
  try {
    mkdirSync(dataDir, { recursive: true });
    writeFileSync(probe, "", { flag: "wx" });
    unlinkSync(probe);
  } catch (e) {
    return { hardFailure: "Data directory: " + String(e), warnings };
  }
  return { hardFailure: null, warnings };
}
