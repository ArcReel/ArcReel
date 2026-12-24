import { spawn, execFile } from "node:child_process";
import { createInterface } from "node:readline";
import { createWriteStream, mkdirSync } from "node:fs";
import { join } from "node:path";
import { DEFAULT_LOCAL_PORT } from "../shared/desktop-bridge";
import { buildSidecarEnv } from "./env-builder";
import type { Runtime } from "./runtime-locator";
import type { RunningSidecar, BootEvent } from "./boot-state-machine";

const prefix = "__ARCREEL_BOOT__:";
export function parseBootLine(line: string): BootEvent | undefined {
  if (!line.startsWith(prefix)) return;
  try {
    const event = JSON.parse(line.slice(prefix.length));
    switch (event.stage) {
      case "boot":
      case "importing":
      case "migrating":
      case "starting_workers":
        return { stage: event.stage };
      case "ready":
        if (
          event.host === "127.0.0.1" &&
          Number.isInteger(event.port) &&
          event.port > 0 &&
          event.port <= 65535 &&
          typeof event.engineVersion === "string"
        )
          return {
            ...event,
            instanceId:
              typeof event.instanceId === "string"
                ? event.instanceId
                : undefined,
          };
        break;
      case "error":
        return { stage: "error", message: event.code + ": " + event.message };
    }
  } catch {
    /* Keep malformed lines in diagnostics only. */
  }
}

export function spawnSidecar(
  runtime: Runtime,
  dataDir: string,
  logsDir: string,
  report: (event: BootEvent) => void,
  instanceIdSeed?: string,
  packaged = true,
): RunningSidecar {
  const preferred = Number(
    process.env.ARCREEL_DESKTOP_PREFERRED_PORT ?? DEFAULT_LOCAL_PORT,
  );
  const windows = process.platform === "win32";
  mkdirSync(logsDir, { recursive: true });
  const log = createWriteStream(join(logsDir, "desktop.log"), { flags: "a" });
  log.on("error", console.error);
  const tail: string[] = [];
  const child = spawn(
    runtime.python,
    [
      "-s",
      "-E",
      "-B",
      "-u",
      "-X",
      "utf8",
      runtime.entry,
      "--preferred-port",
      String(preferred),
      "--own-process-group",
    ],
    {
      cwd: runtime.cwd,
      env: buildSidecarEnv(
        process.platform,
        process.env,
        dataDir,
        runtime.piExe,
        instanceIdSeed,
        packaged,
      ),
      detached: !windows,
      windowsHide: true,
      stdio: "pipe",
    },
  );
  child.stdin.on("error", () => {}); // EOF can race a startup failure.
  for (const stream of [child.stdout, child.stderr]) {
    createInterface({ input: stream, crlfDelay: Infinity }).on(
      "line",
      (line) => {
        log.write(line + "\n");
        tail.push(line.slice(-4096));
        if (tail.length > 200) tail.shift();
        const event = stream === child.stdout && parseBootLine(line);
        if (event) report(event);
      },
    );
  }
  let spawnError = "";
  child.once("error", (error: NodeJS.ErrnoException) => {
    tail.push(String(error));
    spawnError = "spawn " + (error.code ?? "failed");
  });
  // A descendant inheriting stdout can keep "close" pending after Python exits.
  // Release the whole POSIX group even when the group leader exited first.
  function killGroup() {
    if (!child.pid) return;
    try {
      process.kill(-child.pid, "SIGKILL");
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ESRCH")
        console.error(error);
    }
  }
  if (!windows) child.once("exit", killGroup);
  const closed = new Promise<void>((resolve) => {
    child.once("close", (code, signal) => {
      log.end();
      resolve();
      if (spawnError) return report({ stage: "error", message: spawnError });
      report({
        stage: "exit",
        message:
          "Sidecar exited (" +
            (signal ?? code) +
            ")\n" +
            tail.slice(-10).join("\n"),
      });
    });
  });
  return {
    tail,
    async stop() {
      child.stdin.end();
      const force = setTimeout(() => {
        const pid = child.pid;
        if (!pid || child.exitCode !== null || child.signalCode !== null)
          return;
        if (windows) {
          execFile(
            "taskkill",
            ["/PID", String(pid), "/T", "/F"],
            { windowsHide: true },
            (error) => {
              if (error) child.kill("SIGKILL");
            },
          );
        } else {
          killGroup();
        }
      }, 3000);
      await closed;
      clearTimeout(force);
    },
  };
}
