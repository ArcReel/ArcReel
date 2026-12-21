type Stats = Record<"queued" | "running" | "succeeded" | "failed", number>;
type Session = {
  id: string;
  project_name: string;
  episode_id?: number | null;
  status: string;
  attention: "approval" | "question" | null;
};
type Activity = { stats?: Stats; sessions?: Session[] };
export type Notice = {
  kind: "succeeded" | "failed" | "approval" | "question";
  path: string;
};

export function decideActivity(
  previous: Activity | undefined,
  next: Activity,
  background: boolean,
) {
  const { stats, sessions = [] } = next;
  const busy =
    (stats?.queued ?? 0) > 0 ||
    (stats?.running ?? 0) > 0 ||
    sessions.some((s) => s.status === "running" || s.attention);
  const notices: Notice[] = [];
  if (background && previous) {
    for (const kind of ["succeeded", "failed"] as const) {
      if (stats && previous.stats && stats[kind] > previous.stats[kind])
        notices.push({ kind, path: "/app/studio" });
    }
    for (const s of sessions) {
      if (
        s.attention &&
        previous.sessions &&
        previous.sessions.find((p) => p.id === s.id)?.attention !== s.attention
      )
        notices.push({
          kind: s.attention,
          path:
            "/app/studio/" +
            encodeURIComponent(s.project_name) +
            (s.episode_id ? "/episodes/" + s.episode_id + "/script" : "") +
            "?session=" +
            encodeURIComponent(s.id),
        });
    }
  }
  return { busy, notices };
}

async function readActivity<T>(url: string, token?: string): Promise<T> {
  const result = await fetch(url, {
    redirect: "error",
    headers: token ? { Authorization: "Bearer " + token } : {},
    signal: AbortSignal.timeout(2500),
  });
  if (!result.ok) throw Error(String(result.status));
  return result.json() as Promise<T>;
}

export class ActivityMonitor {
  private previous?: Activity;
  private busy = false;
  private blockerId?: number;
  private timer?: NodeJS.Timeout;
  private pending?: Promise<void>;
  private origin?: string;
  private token?: string;
  private generation = 0;
  constructor(
    private deps: {
      mode: "local" | "remote";
      enabled: () => boolean;
      background: () => boolean;
      blocker: {
        start(type: "prevent-app-suspension"): number;
        stop(id: number): void;
      };
      notify: (notice: Notice) => void;
    },
  ) {}
  hasActiveWork() {
    return this.busy;
  }
  syncPower() {
    const awake =
      this.deps.mode === "local" && this.deps.enabled() && this.busy;
    if (awake && this.blockerId === undefined)
      this.blockerId = this.deps.blocker.start("prevent-app-suspension");
    if (!awake && this.blockerId !== undefined) {
      this.deps.blocker.stop(this.blockerId);
      this.blockerId = undefined;
    }
  }
  start(origin: string, token?: string) {
    this.stop();
    this.origin = origin;
    this.token = token;
    void this.refresh();
    this.timer = setInterval(() => void this.refresh(), 3000);
  }
  stop() {
    clearInterval(this.timer);
    this.generation++;
    this.pending = undefined;
    this.origin = undefined;
    this.token = undefined;
    this.previous = undefined;
    this.busy = false;
    this.syncPower();
  }
  refresh() {
    if (!this.origin) return Promise.resolve();
    if (this.pending) return this.pending;
    const gen = this.generation;
    const base = this.origin + "/api/v1";
    // Preserve the last known state of each endpoint independently on transient failures.
    this.pending = Promise.all([
      readActivity<{ stats: Stats }>(base + "/tasks/stats", this.token).catch(
        () => undefined,
      ),
      readActivity<{ sessions: Session[] }>(
        base + "/agent/sessions/active",
        this.token,
      ).catch(() => undefined),
    ])
      .then(([tasks, agent]) => {
        if (gen !== this.generation) return;
        const next = {
          stats: tasks?.stats ?? this.previous?.stats,
          sessions: Array.isArray(agent?.sessions)
            ? agent.sessions.filter(
                (s) =>
                  s &&
                  typeof s.id === "string" &&
                  typeof s.project_name === "string",
              )
            : this.previous?.sessions,
        };
        const decision = decideActivity(
          this.previous,
          next,
          this.deps.background(),
        );
        this.previous = next;
        this.busy = decision.busy;
        this.syncPower();
        decision.notices.forEach(this.deps.notify);
      })
      .finally(() => {
        if (gen === this.generation) this.pending = undefined;
      });
    return this.pending;
  }
}
