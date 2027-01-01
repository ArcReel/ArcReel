import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { useHarnessStatusStore } from "@/stores/harness-status-store";
import { createDeferred } from "@/test/deferred";
import type { EngineAuthProbe } from "@/types/agent/agent-connection";

import { AddCredentialModal } from "./AddCredentialModal";

beforeEach(() => {
  vi.restoreAllMocks();
});

afterEach(() => useHarnessStatusStore.getState().reset());

const missingProbe: EngineAuthProbe = {
  engine_kind: "claude_code", cli_installed: false, logged_in: false, cli_path: null, cli_version: null,
  auth_method: null, state_dir: null, limits: [], available_models: [], account_ref: null, account_label: null, plan_tier: null,
};
const missing = {
  engine_kind: "claude_code", display_name: "Claude Code", installed: false, can_install: true,
  resolved_source: "none", resolved_path: null, real_path: null, explicit_path: null, version: null, manual_install_hint: "",
} as const;

describe("AddCredentialModal", () => {
  it("订阅登录可在原弹窗安装，完成后自动重新检测已有账号", async () => {
    vi.spyOn(API, "probeAgentOAuth").mockResolvedValueOnce(missingProbe).mockResolvedValue({
      ...missingProbe, cli_installed: true, logged_in: true, account_label: "Creator",
    });
    vi.spyOn(API, "listAgentCliStatuses").mockResolvedValueOnce({ engines: [missing] })
      .mockResolvedValue({ engines: [{ ...missing, installed: true }] });
    const job = { id: "one", action: "install", phase: "download", error: null } as const;
    const start = vi.spyOn(API, "startAgentCliJob").mockResolvedValue(job);
    vi.spyOn(API, "getAgentCliJob").mockResolvedValue({ ...job, phase: "completed" });
    const close = vi.fn();
    render(<AddCredentialModal open onSubmit={vi.fn()} onClose={close} />);

    const install = await screen.findByRole("button", { name: "安装 Claude Code" });
    vi.useFakeTimers();
    await act(async () => { fireEvent.click(install); });
    expect(start).toHaveBeenCalledWith("claude_code", "install");
    expect(screen.getByText("正在下载")).toBeVisible();
    expect(screen.getByRole("button", { name: "添加" })).toBeDisabled();
    await act(async () => vi.runOnlyPendingTimersAsync());
    expect(screen.getByText(/Creator/)).toBeVisible();
    expect(screen.getByRole("button", { name: "添加" })).toBeEnabled();
    expect(close).not.toHaveBeenCalled();
  });

  it("不支持自动安装时可关闭弹窗前往 Harness 手动安装或配置路径", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "probeAgentOAuth").mockResolvedValue(missingProbe);
    vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [{ ...missing, can_install: false }] });
    const close = vi.fn();
    render(<AddCredentialModal open onSubmit={vi.fn()} onClose={close} />);

    const link = await screen.findByRole("link", { name: /手动安装或配置路径/ });
    expect(link).toHaveAttribute("href", "/app/settings?section=agent-harness");
    expect(screen.queryByRole("button", { name: "安装 Claude Code" })).not.toBeInTheDocument();
    expect(screen.getByRole("dialog")).not.toHaveTextContent("CLI");
    await user.click(link);
    expect(close).toHaveBeenCalledOnce();
  });

  it("编辑显示名不会写入会话默认值", async () => {
    const user = userEvent.setup();
    const submit = vi.fn().mockResolvedValue(undefined);
    render(<AddCredentialModal open mode="edit" initial={{ engine_kind: "codex" }}
      onSubmit={submit} onClose={vi.fn()} />);
    const save = screen.getByRole("button", { name: "保存" });
    expect(save).toBeDisabled();
    expect(screen.getByRole("button", { name: "取消" })).toBeVisible();
    expect(screen.queryByText("默认模型")).not.toBeInTheDocument();
    expect(screen.queryByText("推理强度")).not.toBeInTheDocument();
    await user.type(screen.getByLabelText("显示名"), "Office");
    await user.click(save);
    expect(submit).toHaveBeenCalledWith(expect.objectContaining({ display_name: "Office" }));
    expect(submit.mock.calls[0][0]).not.toHaveProperty("model");
    expect(submit.mock.calls[0][0]).not.toHaveProperty("reasoning_effort");
  });

  it("ACP 预设保存并离开时只关闭弹窗，返回按钮才回到选择器", async () => {
    const user = userEvent.setup();
    const back = vi.fn();
    const close = vi.fn();
    const submit = vi.fn().mockResolvedValue(undefined);
    render(
      <LeaveGuardProvider>
        <AddCredentialModal open initial={{ source_kind: "local_acp", engine_kind: "acp", cli_path: "example" }}
          onSubmit={submit} onClose={close} onCancel={back} />
      </LeaveGuardProvider>,
    );
    await user.click(screen.getByRole("button", { name: "返回" }));
    expect(back).toHaveBeenCalledTimes(1);
    back.mockClear();
    await user.type(screen.getByLabelText("显示名"), "Draft");
    await user.click(screen.getByRole("button", { name: "返回" }));
    await user.click(await screen.findByRole("button", { name: "保存并离开" }));
    expect(submit).toHaveBeenCalledWith(expect.objectContaining({ display_name: "Draft", cli_path: "example" }));
    expect(close).toHaveBeenCalledTimes(1);
    expect(back).not.toHaveBeenCalled();
  });

  it("账号尚未确认时，填写显示名后也不能通过离开提示保存", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "probeAgentOAuth").mockImplementation(() => new Promise(() => {}));
    const close = vi.fn();
    render(
      <LeaveGuardProvider>
        <AddCredentialModal open onSubmit={vi.fn()} onClose={close} />
      </LeaveGuardProvider>,
    );

    await user.type(screen.getByLabelText("显示名"), "Draft");
    expect(screen.getByRole("button", { name: "添加" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "取消" }));
    const discard = await screen.findByRole("button", { name: "放弃修改" });
    expect(screen.queryByRole("button", { name: "保存并离开" })).not.toBeInTheDocument();
    await user.click(discard);
    expect(close).toHaveBeenCalledTimes(1);
  });

  it("获取授权链接后，迟到的已登录探测结果不会遮住正在进行的授权", async () => {
    const user = userEvent.setup();
    const probe = createDeferred<EngineAuthProbe>();
    vi.spyOn(API, "probeAgentOAuth").mockReturnValue(probe.promise);
    vi.spyOn(API, "startAgentOAuthLogin").mockResolvedValue({
      engine_kind: "claude_code", login_id: "login-1", mode: "remote_callback", status: "pending",
      authorize_url: "https://example.com/authorize", user_code: null, error: null,
      account_ref: null, account_label: null, plan_tier: null,
    });
    render(<AddCredentialModal open onSubmit={vi.fn()} onClose={vi.fn()} />);

    expect(screen.queryByText(/默认模型|推理强度|自定义模型|可用模型/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "获取授权链接" }));
    expect(await screen.findByRole("link", { name: /打开官方授权页/ })).toBeVisible();
    await act(async () => probe.resolve({
      engine_kind: "claude_code", cli_installed: true, logged_in: true, cli_path: null,
      cli_version: null, auth_method: null, state_dir: null, limits: [], available_models: [],
      account_ref: "a", account_label: "Account A", plan_tier: null,
    }));

    expect(screen.getByRole("link", { name: /打开官方授权页/ })).toBeVisible();
    expect(screen.getByPlaceholderText("粘贴授权码或回调网址")).toBeEnabled();
    expect(screen.getByRole("button", { name: "添加" })).toBeDisabled();
  });

  it("编辑时只重新检测到不同账号也能保存并离开", async () => {
    const user = userEvent.setup();
    const submit = vi.fn().mockResolvedValue(undefined);
    const account = { account_ref: "b", account_label: "Account B", plan_tier: "new" };
    vi.spyOn(API, "probeAgentOAuth").mockResolvedValue({
      ...account, engine_kind: "codex", cli_installed: true, logged_in: true, cli_path: null,
      cli_version: null, auth_method: null, state_dir: null, limits: [], available_models: [],
    });
    render(
      <LeaveGuardProvider>
        <AddCredentialModal
          open
          mode="edit"
          initial={{ engine_kind: "codex", account_ref: "a" }}
          onSubmit={submit}
          onClose={vi.fn()}
        />
      </LeaveGuardProvider>,
    );

    expect(screen.queryByRole("combobox", { name: "Harness" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "重新检测" }));
    await screen.findByText(/Account B/);
    await user.click(screen.getByRole("button", { name: "取消" }));
    await user.click(await screen.findByRole("button", { name: "保存并离开" }));
    expect(submit).toHaveBeenCalledWith(expect.objectContaining(account));
  });
});
