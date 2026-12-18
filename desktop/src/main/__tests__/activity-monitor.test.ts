import { afterEach, expect, it, vi } from "vitest";
import { ActivityMonitor, decideActivity } from "../activity-monitor";
const idle = {
  stats: { queued: 0, running: 0, succeeded: 1, failed: 0 },
  sessions: [],
};
const session = {
  id: "1",
  project_name: "A B",
  episode_id: 2,
  status: "running",
  attention: null,
};
afterEach(() => vi.unstubAllGlobals());
it("only reports new background transitions, including attention changes", () => {
  const waiting = {
    ...idle,
    sessions: [{ ...session, attention: "approval" as const }],
  };
  const done = {
    stats: { ...idle.stats, succeeded: 3, failed: 1 },
    sessions: [{ ...session, attention: "question" as const }],
  };
  expect(decideActivity(undefined, waiting, true)).toEqual({
    busy: true,
    notices: [],
  });
  expect(decideActivity(idle, waiting, false).notices).toEqual([]);
  expect(decideActivity(idle, waiting, true).notices[0]).toEqual({
    kind: "approval",
    path: "/app/studio/A%20B/episodes/2/script?session=1",
  });
  expect(
    decideActivity(waiting, done, true).notices.map((n) => n.kind),
  ).toEqual(["succeeded", "failed", "question"]);
  expect(decideActivity(done, done, true).notices).toEqual([]);
  expect(
    decideActivity(
      done,
      { ...idle, sessions: [{ ...session, status: "error" }] },
      true,
    ).busy,
  ).toBe(false);
});
it.each(["local", "remote"] as const)(
  "tracks all projects while backgrounded in %s mode",
  async (mode) => {
    const blocker = { start: vi.fn(() => 0), stop: vi.fn() };
    let enabled = true;
    let data = {
      stats: { ...idle.stats, queued: 1 },
      sessions: [] as (typeof session)[],
    };
    const fetcher = vi.fn(async () => Response.json(data));
    vi.stubGlobal("fetch", fetcher);
    const m = new ActivityMonitor({
      mode,
      blocker,
      enabled: () => enabled,
      notify: vi.fn(),
      background: () => true,
    });
    m.start("http://127.0.0.1:12410");
    try {
      await m.refresh();
      expect(fetcher.mock.calls.map((call) => Array.from(call)[0])).toEqual([
        "http://127.0.0.1:12410/api/v1/tasks/stats",
        "http://127.0.0.1:12410/api/v1/agent/sessions/active",
      ]);
      expect(m.hasActiveWork()).toBe(true);
      enabled = false;
      m.syncPower();
      if (mode === "local") expect(blocker.stop).toHaveBeenCalledWith(0);
      enabled = true;
      data = { ...idle, sessions: [session] };
      await m.refresh();
      expect(m.hasActiveWork()).toBe(true);
      data = idle;
      await m.refresh();
      expect(m.hasActiveWork()).toBe(false);
      expect(blocker.start).toHaveBeenCalledTimes(mode === "local" ? 2 : 0);
      expect(blocker.stop).toHaveBeenCalledTimes(mode === "local" ? 2 : 0);
    } finally {
      m.stop();
    }
  },
);
it("does not replay historical notices after a partial first poll", () => {
  const active = { ...idle.stats, running: 1 };
  expect(decideActivity({ sessions: [] }, { stats: active }, true)).toEqual({
    busy: true,
    notices: [],
  });
  expect(
    decideActivity(
      { stats: active },
      {
        stats: idle.stats,
        sessions: [{ ...session, status: "idle", attention: "question" }],
      },
      true,
    ),
  ).toEqual({ busy: true, notices: [] });
});

it("retains the last known activity until recovery and releases on shutdown", async () => {
  const blocker = { start: vi.fn(() => 17), stop: vi.fn() };
  const fetcher = vi.fn(async () =>
    Response.json({ ...idle, sessions: [session] }),
  );
  vi.stubGlobal("fetch", fetcher);
  const monitor = new ActivityMonitor({
    mode: "local",
    blocker,
    enabled: () => true,
    background: () => false,
    notify: vi.fn(),
  });
  monitor.start("http://127.0.0.1:12410");
  try {
    await monitor.refresh();
    fetcher.mockRejectedValue(Error("offline"));
    await monitor.refresh();
    expect(monitor.hasActiveWork()).toBe(true);
    expect(blocker.start).toHaveBeenCalledExactlyOnceWith(
      "prevent-app-suspension",
    );
    expect(blocker.stop).not.toHaveBeenCalled();
  } finally {
    monitor.stop();
  }
  expect(blocker.stop).toHaveBeenCalledWith(17);
});
