import { it, expect, vi, afterEach } from "vitest";
import { BootStateMachine, type BootEvent } from "../boot-state-machine";
afterEach(() => {
  vi.useRealTimers();
});
function setup() {
  const events: Array<(event: BootEvent) => void> = [];
  let count = 0,
    max = 0;
  const machine = new BootStateMachine({
    publish: () => {},
    preflight: () => ({ warnings: [], hardFailure: null }),
    spawn(report) {
      events.push(report);
      max = Math.max(max, ++count);
      return {
        tail: [],
        async stop() {
          await Promise.resolve();
          count--;
        },
      };
    },
  });
  return { machine, events, counts: () => ({ max, count }) };
}
it("serializes stop and spawn and ignores stale events", async () => {
  const { machine, events, counts } = setup();
  await Promise.all([machine.start(), machine.start()]);
  expect(events).toHaveLength(1);
  await Promise.all([
    machine.restart(),
    machine.retry(),
    machine.stop(),
    machine.start(),
  ]);
  events[0]({ stage: "error", message: "EAGAIN" });
  expect(machine.snapshot.state).toBe("spawning");
  expect(counts()).toEqual({ max: 1, count: 1 });
  await Promise.all([machine.retry(), machine.stop(), machine.stop()]);
  expect(counts().count).toBe(0);
  expect(machine.snapshot.state).toBe("stopped");
});
it.each([
  ["database is locked", 2],
  ["ModuleNotFoundError", 1],
  ["unknown", 1],
] as const)("bounds retries for %s", async (message, n) => {
  const { machine, events } = setup();
  await machine.start();
  for (let i = 0; i < n; i++) {
    events[i]({ stage: "error", message });
    await new Promise<void>((resolve) => setImmediate(resolve));
  }
  expect(events).toHaveLength(n);
  expect(machine.snapshot.state).toBe("maintenance");
});
it.each([
  [undefined, "Sidecar exited (3221225781)", "early_exit", "ntstatus_dll_not_found"],
  [
    undefined,
    "Sidecar exited (1)\nModuleNotFoundError: No module named 'encodings'",
    "missing_module",
    "stdlib_missing",
  ],
  [
    undefined,
    "Sidecar exited (1)\nImportError: DLL load failed while importing _ssl: Access is denied.",
    "dll_load_failed",
    "dll_access_denied",
  ],
  [undefined, "Sidecar exited (1)\nC:\\API_KEY\\runtime", "early_exit", undefined],
  ["boot", "Sidecar exited (1)", "unknown", undefined],
  [
    "boot",
    "Sidecar exited (1)\nTraceback (most recent call last):\nImportError: DLL load failed",
    "dll_load_failed",
    undefined,
  ],
  ["ready", "Sidecar exited (1)", "unknown", undefined],
] as const)(
  "classifies an exit after %s with %s",
  async (stage, message, cause, detail) => {
    const { machine, events } = setup();
    await machine.start();
    if (stage === "boot") events[0]({ stage });
    if (stage === "ready")
      events[0]({ stage, engineVersion: "1", port: 12410 });
    events[0]({ stage: "exit", message });
    await new Promise<void>((resolve) => setImmediate(resolve));
    expect(machine.snapshot).toMatchObject({
      state: "maintenance",
      failureCause: cause,
      failureDetail: detail,
      failedStage: stage ?? "spawning",
    });
  },
);
it("times each stage separately, never extends a stall on duplicates, disarms at ready", async () => {
  vi.useFakeTimers();
  const { machine, events } = setup();
  await machine.start();
  events[0]({ stage: "importing" });
  await vi.advanceTimersByTimeAsync(89_999);
  events[0]({ stage: "migrating" });
  await vi.advanceTimersByTimeAsync(89_999);
  expect(events).toHaveLength(1);
  events[0]({ stage: "migrating" });
  await vi.advanceTimersByTimeAsync(1);
  expect(events).toHaveLength(2);
  events[1]({ stage: "ready", engineVersion: "1", port: 12410 });
  await vi.advanceTimersByTimeAsync(180_000);
  expect(machine.snapshot.state).toBe("ready");
  await machine.stop();
});
it("waits for a pending shutdown even if a new request supersedes it", async () => {
  const exit = Promise.withResolvers<void>();
  const spawn = vi.fn(() => ({ tail: [], stop: () => exit.promise }));
  const machine = new BootStateMachine({
    publish: () => {},
    preflight: () => ({ warnings: [], hardFailure: null }),
    spawn,
  });
  await machine.start();
  const shutdown = machine.stop();
  await Promise.resolve();
  expect(machine.snapshot.state).toBe("stopping");
  const restart = machine.restart();
  await Promise.resolve();
  expect(spawn).toHaveBeenCalledTimes(1);
  exit.resolve();
  await Promise.all([shutdown, restart]);
  expect(spawn).toHaveBeenCalledTimes(2);
  await machine.stop();
});
