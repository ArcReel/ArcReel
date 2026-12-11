import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { API } from "@/api";
import { LeaveGuardProvider, useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { useAppStore } from "@/stores/app-store";
import { createDeferred } from "@/test/deferred";
import type { CliEngineStatus, CliJobStatus } from "@/types";
import { AgentCliSection } from "./AgentCliSection";

function job(engine: string): CliJobStatus {
  return {
    engine_kind: engine,
    job_id: engine + "-install",
    action: "install",
    status: "running",
    stage: "downloading",
    progress_percent: 10,
    version: null,
    error: null,
    message: null,
    started_at: "",
    finished_at: null,
  };
}

function engine(name: string, activeJob: CliJobStatus | null = null): CliEngineStatus {
  return {
    engine_kind: name,
    display_name: name,
    installed: false,
    resolved_path: null,
    real_path: null,
    resolved_source: "none",
    explicit_path: null,
    version: null,
    install_channel: "none",
    update_policy: "managed_verified",
    supports_managed_distribution: true,
    managed_version: null,
    managed_versions: [],
    active_lease_count: 0,
    update_command: null,
    manual_install_hint: "",
    active_job: activeJob,
  };
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

async function tick() {
  await act(() => vi.advanceTimersByTimeAsync(800));
}

it("resumes a running job on mount and after a poll error without duplicating polls", async () => {
  vi.useFakeTimers();
  const active = job("codex");
  const list = vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [engine("codex", active)] });
  const poll = vi.spyOn(API, "getAgentCliJob").mockRejectedValueOnce(new Error("offline")).mockResolvedValue(active);
  await act(async () => { render(<AgentCliSection />); });
  await tick();
  expect(list).toHaveBeenCalledTimes(2);
  await tick();
  expect(poll.mock.calls.map(([id]) => id)).toEqual([active.job_id, active.job_id]);
});

it("keeps polling both engines after two installations start", async () => {
  vi.useFakeTimers();
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [engine("claude_code"), engine("codex")] });
  vi.spyOn(API, "installAgentCli").mockImplementation(async (name) => job(name));
  const poll = vi.spyOn(API, "getAgentCliJob").mockImplementation(async (id) => job(id.split("-")[0]));
  await act(async () => { render(<AgentCliSection />); });
  for (const button of screen.getAllByRole("button", { name: "安装托管版本" })) {
    await act(async () => { fireEvent.click(button); });
  }
  await tick();
  expect(poll.mock.calls.map(([id]) => id).sort()).toEqual(["claude_code-install", "codex-install"]);
});

it("aborts an in-flight poll on unmount and ignores its late completion", async () => {
  vi.useFakeTimers();
  const active = job("codex");
  const pending = createDeferred<CliJobStatus>();
  const list = vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [engine("codex")] });
  vi.spyOn(API, "installAgentCli").mockResolvedValue(active);
  const poll = vi.spyOn(API, "getAgentCliJob").mockReturnValue(pending.promise);
  const view = render(<AgentCliSection />);
  await act(async () => {});
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "安装托管版本" })); });
  await tick();
  view.unmount();
  const previousToast = useAppStore.getState().toast;
  await act(async () => { pending.resolve({ ...active, status: "completed" }); });
  expect(poll.mock.calls[0][1]?.signal?.aborted).toBe(true);
  expect(useAppStore.getState().toast).toBe(previousToast);
  expect(list).toHaveBeenCalledTimes(1);
});

it("keeps the edited path when save-and-leave fails and permits a successful retry", async () => {
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [engine("codex")] });
  const save = vi.spyOn(API, "setAgentCliPath")
    .mockRejectedValueOnce(new Error("missing"))
    .mockResolvedValue(engine("codex"));
  const left = vi.fn();
  function Navigation() {
    const confirmLeave = useConfirmLeave();
    return <button onClick={() => confirmLeave(left)}>leave</button>;
  }
  render(
    <LeaveGuardProvider>
      <AgentCliSection />
      <Navigation />
    </LeaveGuardProvider>,
  );
  const leave = screen.getByText("leave");
  fireEvent.click(await screen.findByRole("button", { name: "配置路径" }));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "/opt/bin/codex" } });
  fireEvent.click(leave);
  const guard = await screen.findByRole("alertdialog", { name: "有未保存的修改" });
  await act(async () => { fireEvent.click(within(guard).getByRole("button", { name: "保存并离开" })); });
  expect(left).not.toHaveBeenCalled();
  expect(save).toHaveBeenCalledWith("codex", "/opt/bin/codex");
  fireEvent.click(leave);
  fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "保存并离开" }));
  await act(async () => {});
  expect(left).toHaveBeenCalledTimes(1);
});
