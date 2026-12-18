import { afterEach, expect, it, vi } from "vitest";
import { ActivityMonitor, decideActivity } from "../activity-monitor";
const idle = {
  stats: { queued: 0, running: 0, succeeded: 1, failed: 0 },
  sessions: [],
};
const session = {
  id: "1",
  project_name: "A B",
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
    path: "/app/studio/A%20B?session=1",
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
