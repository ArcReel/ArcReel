import type { BootStage, BootStatusSnapshot } from "../shared/desktop-bridge";
import { classifyFailure } from "./classify-failure";
import type { PreflightResult } from "./preflight";

export type BootEvent =
  | { stage: Exclude<BootStage, "error" | "ready"> }
  | { stage: "ready"; port: number; engineVersion: string; instanceId?: string }
  | { stage: "error" | "exit"; message: string };
export interface RunningSidecar {
  stop(): Promise<void>;
  tail: string[];
}
interface Dependencies {
  preflight(): PreflightResult;
  spawn(report: (event: BootEvent) => void): RunningSidecar;
  publish(snapshot: BootStatusSnapshot): void;
  stallMs?: number;
  schedule?: (callback: () => void, ms: number) => () => void;
}

function schedule(callback: () => void, ms: number) {
  const timer = setTimeout(callback, ms);
  return () => clearTimeout(timer);
}

export class BootStateMachine {
  snapshot: BootStatusSnapshot = { state: "idle", generation: 0 };
  private generation = 0;
  private current?: RunningSidecar;
  private queue = Promise.resolve();
  private cancelTimer?: () => void;
  private wanted = false;

  constructor(private deps: Dependencies) {}
  start() {
    return this.wanted ? this.queue : this.restart();
  }
  retry() {
    return this.restart();
  }
  restart() {
    this.wanted = true;
    return this.replace("start");
  }
  stop() {
    this.wanted = false;
    return this.replace("stop");
  }

  private publish(
    state: BootStatusSnapshot["state"],
    fields: Partial<BootStatusSnapshot> = {},
  ) {
    this.snapshot = { state, generation: this.generation, ...fields };
    this.deps.publish(this.snapshot);
  }

  // Invalidate callbacks immediately. Only the queue may release or acquire a process.
  private replace(
    action:
      | "start"
      | "stop"
      | "retry"
      | { message: string; failure: ReturnType<typeof classifyFailure> },
  ) {
    const generation = ++this.generation;
    this.cancelTimer?.();
    this.queue = this.queue.then(async () => {
      if (generation !== this.generation) return;
      const failedStage = this.snapshot.stage ?? this.snapshot.state;
      const tail = this.current?.tail ?? [];
      if (this.current) {
        this.publish(action === "retry" ? "retrying" : "stopping");
        await this.current.stop();
        this.current = undefined;
      }
      if (generation !== this.generation) return;
      if (action === "stop") return this.publish("stopped");
      if (typeof action === "object") {
        this.wanted = false;
        const { failure, message } = action;
        return this.publish("maintenance", {
          failureCause: failure.cause,
          failureErrno: failure.errno,
          failureOp: failure.op,
          failedStage,
          stage: "error",
          tail: [...tail, message].slice(-200),
          conclusion: failure.conclusion,
        });
      }
      const fail = (message: string, exitedBeforeBoot = false) => {
        const failure = classifyFailure(
          message,
          exitedBeforeBoot,
          this.snapshot.stage,
        );
        const retry = action !== "retry" && failure.retry;
        void this.replace(retry ? "retry" : { message, failure });
      };
      const arm = () => {
        this.cancelTimer?.();
        this.cancelTimer = (this.deps.schedule ?? schedule)(() => {
          if (generation === this.generation)
            fail(
              "Stage stall timeout: " +
                (this.snapshot.stage ?? this.snapshot.state),
            );
        }, this.deps.stallMs ?? 90_000);
      };
      try {
        this.publish("preflighting");
        const { hardFailure } = this.deps.preflight();
        if (hardFailure) return fail(hardFailure);
        this.publish("spawning");
        arm();
        this.current = this.deps.spawn((event) => {
          if (generation !== this.generation) return;
          if (event.stage === "error") return fail(event.message);
          if (event.stage === "exit")
            return fail(event.message, this.snapshot.state === "spawning");
          if (this.snapshot.state === "ready") return;
          if (event.stage === "ready") {
            this.cancelTimer?.();
            this.publish("ready", {
              stage: "ready",
              port: event.port,
              engineVersion: event.engineVersion,
              instanceId: event.instanceId,
            });
          } else if (event.stage !== this.snapshot.stage) {
            arm();
            this.publish("stage", { stage: event.stage });
          }
        });
      } catch (error) {
        fail(String(error));
      }
    });
    return this.queue;
  }
}
