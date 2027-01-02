import { randomBytes } from "node:crypto";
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
  for (const [label, file] of [
    ["python", runtime.python],
    ["entry", runtime.entry],
  ] as const) {
    try {
      if (!statSync(file).isFile())
        return {
          hardFailure: `Missing runtime ${label}: ${file}`,
          warnings,
        };
    } catch (error) {
      return {
        hardFailure: `Missing runtime ${label}: ${String(error)}`,
        warnings,
      };
    }
  }
  try {
    probeDataDir(dataDir, { create: true });
    return { hardFailure: null, warnings };
  } catch (error) {
    return { hardFailure: "Data directory: " + String(error), warnings };
  }
}

export function probeDataDir(dataDir: string, { create = false } = {}) {
  // Recursive mkdir on an existing Windows volume root can fail with EPERM.
  const existing = statSync(dataDir, { throwIfNoEntry: !create });
  if (!existing) mkdirSync(dataDir, { recursive: true });
  else if (!existing.isDirectory()) throw Error("ENOTDIR: " + dataDir);
  const probe = join(
    dataDir,
    `.arcreel-write-probe-${process.pid}-${randomBytes(4).toString("hex")}`,
  );
  writeFileSync(probe, "", { flag: "wx" });
  unlinkSync(probe);
}
