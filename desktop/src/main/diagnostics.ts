import { open } from "node:fs/promises";
import { release } from "node:os";
import { strFromU8, strToU8, unzipSync, zipSync } from "fflate";
import type { BootStatusSnapshot, DesktopHost } from "../shared/desktop-bridge";

export function redact(text: string, home: string) {
  return text
    .replaceAll(home, "~")
    .replaceAll(JSON.stringify(home).slice(1, -1), "~")
    .replace(
      /(authorization["']?\s*[:=]\s*["']?(?:bearer\s+)?|(?:token|api[_-]?key|password|secret)["']?\s*[:=]\s*["']?)[^\s"',&}]+/gi,
      "$1[redacted]",
    )
    .replace(/\b(?:sk-|arc[-_])[\w-]{12,}/g, "[redacted]");
}

async function logTail(path: string) {
  const file = await open(path, "r");
  try {
    const { size } = await file.stat();
    const buf = Buffer.alloc(Math.min(size, 2 * 1024 * 1024));
    await file.read(buf, 0, buf.length, size - buf.length);
    return buf.toString();
  } finally {
    await file.close();
  }
}

export async function diagnosticsBundle(args: {
  snapshot: BootStatusSnapshot;
  home: string;
  log: string;
  releaseVersion: string;
  data: Awaited<ReturnType<DesktopHost["fs"]["getDataDirInfo"]>>;
}) {
  const { snapshot, home, log, releaseVersion, data } = args;
  const files: Record<string, Uint8Array> = {};
  const encode = (value: string) => strToU8(redact(value, home));
  try {
    const response = await fetch(
      "http://127.0.0.1:" + snapshot.port + "/api/v1/system/logs/download",
      {
        redirect: "error",
        signal: AbortSignal.timeout(15000),
      },
    );
    if (!response.ok) throw Error("Backend unavailable");
    const backend = unzipSync(new Uint8Array(await response.arrayBuffer()), {
      filter: (entry) =>
        /^(diagnostics\.txt|logs\/[^/\\:]+)$/.test(entry.name) &&
        !entry.name.endsWith(".") &&
        entry.size <= 20 * 1024 * 1024,
    });
    for (const [name, bytes] of Object.entries(backend))
      files[name] = encode(strFromU8(bytes));
  } catch {
    files["diagnostics.txt"] = strToU8("Backend diagnostics unavailable");
  }
  files["desktop.log"] = encode(await logTail(log).catch(() => ""));
  files["desktop-diagnostics.txt"] = encode(
    JSON.stringify(
      {
        os: process.platform,
        release: release(),
        arch: process.arch,
        electron: process.versions.electron,
        releaseVersion,
        engineVersion: snapshot.engineVersion,
        dataDir: data.path,
        freeBytes: data.freeBytes,
        isOneDrive: data.isOneDrive,
        snapshot,
      },
      null,
      2,
    ),
  );
  return zipSync(files, { level: 1 });
}
