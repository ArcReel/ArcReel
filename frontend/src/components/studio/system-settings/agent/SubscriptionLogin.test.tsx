import userEvent from "@testing-library/user-event";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createDeferred } from "@/test/deferred";
import type { EngineAuthProbe, OAuthLoginStart } from "@/types/agent/agent-connection";
import { AddCredentialModal } from "./AddCredentialModal";

const loggedOut: EngineAuthProbe = {
  engine_kind: "claude_code",
  cli_installed: true,
  cli_path: null,
  cli_version: null,
  logged_in: false,
  auth_method: null,
  account_ref: null,
  account_label: null,
  plan_tier: null,
  state_dir: null,
  limits: [],
  available_models: [],
};
const account = { account_ref: "account-B", account_label: "Creator B", plan_tier: "pro" };
const loggedIn = { ...loggedOut, ...account, logged_in: true };
const pending: OAuthLoginStart = {
  login_id: "login-1",
  engine_kind: "claude_code",
  mode: "browser",
  status: "pending",
  authorize_url: "https://example.com/authorize",
  user_code: null,
  account_ref: null,
  account_label: null,
  plan_tier: null,
  error: null,
};
const completed: OAuthLoginStart = { ...pending, ...account, status: "completed" };

function openSubscription(engine_kind = "claude_code") {
  const props = { onSubmit: vi.fn(), onClose: vi.fn() };
  const modal = render(<AddCredentialModal open initial={{ engine_kind }} {...props} />);
  return { ...modal, props };
}

function browserLogin() {
  fireEvent.click(screen.getByRole("button", { name: /获取授权链接|重新获取链接/ }));
}

describe("subscription login", () => {
  const routes = new Map<string, (request: Request) => Promise<unknown>>();
  function respondAt(method: string, path: string, body: unknown) {
    const respond = vi.fn<(_: Request) => Promise<unknown>>().mockResolvedValue(body);
    routes.set(`${method} /api/v1${path}`, respond);
    return respond;
  }

  let probe: ReturnType<typeof respondAt>;
  let start: ReturnType<typeof respondAt>;

  beforeEach(() => {
    routes.clear();
    vi.stubGlobal("fetch", async (input: string, init: RequestInit) => {
      const request = new Request(new URL(input, "http://localhost"), init);
      const route = routes.get(`${request.method} ${new URL(request.url).pathname}`);
      if (!route) return Response.json({ detail: "Not found" }, { status: 404 });
      return Response.json(await route(request));
    });
    probe = respondAt("GET", "/agent/oauth/probe", loggedOut);
    start = respondAt("POST", "/agent/oauth/login", pending);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("opens the official link in this browser, copies it and submits an authorization code", async () => {
    const callback = respondAt("POST", "/agent/oauth/login/login-1/callback", completed);
    const user = userEvent.setup();
    openSubscription();
    expect(screen.queryByRole("button", { name: "打开浏览器登录" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "获取授权链接" }));
    expect(await start.mock.calls[0][0].json()).toMatchObject({ mode: "remote_callback" });
    const link = await screen.findByRole("link", { name: /打开官方授权页/ });
    expect(link).toHaveAttribute("href", pending.authorize_url);
    expect(link).toHaveAttribute("target", "_blank");
    await user.click(screen.getByRole("button", { name: "复制链接" }));
    expect(await navigator.clipboard.readText()).toBe(pending.authorize_url);
    await user.type(screen.getByPlaceholderText("粘贴授权码或回调网址"), "abc123");
    await user.click(screen.getByRole("button", { name: "完成登录" }));
    expect(await callback.mock.calls[0][0].json()).toMatchObject({ code: "abc123" });
  });

  it("keeps a rejected callback visible across pending polls until the input changes", async () => {
    vi.useFakeTimers();
    respondAt("POST", "/agent/oauth/login/login-1/callback", null).mockRejectedValue(new Error("Invalid callback"));
    const poll = respondAt("GET", "/agent/oauth/login/login-1", pending);
    openSubscription();
    await act(async () => browserLogin());
    const input = screen.getByPlaceholderText("粘贴授权码或回调网址");
    fireEvent.change(input, { target: { value: "http://localhost:1455/auth/callback?code=wrong" } });
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "完成登录" })));
    expect(within(screen.getByRole("group", { name: /Claude/ })).getByRole("alert")).toHaveTextContent("Invalid callback");
    await act(async () => vi.advanceTimersByTimeAsync(4100));
    expect(poll).toHaveBeenCalledTimes(2);
    expect(within(screen.getByRole("group", { name: /Claude/ })).getByRole("alert")).toHaveTextContent("Invalid callback");
    expect(input).toHaveAccessibleDescription("Invalid callback");
    fireEvent.change(input, { target: { value: "new code" } });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(input).not.toBeInvalid();
  });

  it("follows the requested callback interaction independently of the engine", async () => {
    start.mockResolvedValue({ ...pending, interaction: {
      kind: "paste_callback_url", authorize_url: pending.authorize_url, user_code: null,
    } });
    const callback = respondAt("POST", "/agent/oauth/login/login-1/callback", completed);
    openSubscription();
    await act(async () => browserLogin());
    const input = screen.getByPlaceholderText("粘贴完整回调网址");
    const submit = screen.getByRole("button", { name: "完成登录" });
    fireEvent.change(input, { target: { value: "abc" } });
    expect(submit).toBeDisabled();
    const url = "https://example.com/return?code=abc&state=state";
    fireEvent.change(input, { target: { value: url } });
    await act(async () => fireEvent.click(submit));
    expect(await callback.mock.calls[0][0].json()).toMatchObject({ callback_url: url });
  });

  it("offers probed and custom model IDs only when editing", async () => {
    probe.mockResolvedValue({ ...loggedIn, available_models: [{ id: "fast" }, { modelId: "large" }] });
    const onSubmit = vi.fn();
    render(<AddCredentialModal open mode="edit" initial={{ models: ["old"] }} onSubmit={onSubmit} onClose={vi.fn()} />);
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "重新检测" })));
    expect(screen.queryByText("默认模型")).not.toBeInTheDocument();
    expect(screen.queryByText("推理强度")).not.toBeInTheDocument();
    expect(screen.getByText("old")).not.toBeVisible();
    fireEvent.click(screen.getByText("自定义模型"));
    fireEvent.click(screen.getByRole("button", { name: "old" }));
    fireEvent.click(screen.getByRole("button", { name: "fast" }));
    fireEvent.change(screen.getByPlaceholderText("Model ID"), { target: { value: " custom " } });
    fireEvent.click(screen.getByRole("button", { name: "添加模型" }));
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ models: ["fast", "custom"] })));
  });

  it("switches accounts using a Codex device code and polls through verification", async () => {
    userEvent.setup();
    vi.useFakeTimers();
    const device = { ...pending, engine_kind: "codex", authorize_url: null, interaction: {
      kind: "device_code", authorize_url: pending.authorize_url, user_code: "ABCD-1234",
    } };
    probe.mockResolvedValueOnce({ ...loggedIn, account_label: "Creator A" }).mockResolvedValue(loggedIn);
    start.mockResolvedValue(device);
    const poll = respondAt("GET", "/agent/oauth/login/login-1", { ...completed, engine_kind: "codex" })
      .mockResolvedValueOnce({ ...device, status: "verifying", status_message: "Confirming with OpenAI" });
    const { props } = openSubscription("codex");
    await act(async () => vi.advanceTimersByTimeAsync(0));
    expect(screen.getByText(/Creator A/)).toBeVisible();
    expect(screen.queryByText(/在浏览器中授权/)).not.toBeInTheDocument();
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "切换账号" })));
    expect(screen.getByText("ABCD-1234")).toBeVisible();
    expect(screen.getByRole("link")).toHaveAttribute("href", pending.authorize_url);
    expect(screen.queryByPlaceholderText(/粘贴/)).not.toBeInTheDocument();
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "复制设备码" })));
    expect(await navigator.clipboard.readText()).toBe("ABCD-1234");
    await act(async () => vi.advanceTimersByTimeAsync(2000));
    expect(screen.getByRole("status")).toHaveTextContent("正在确认登录");
    expect(screen.getByText("Confirming with OpenAI")).toBeVisible();
    expect(screen.getByRole("button", { name: "添加" })).toBeDisabled();
    await act(async () => vi.advanceTimersByTimeAsync(2000));
    expect(screen.getByText(/Creator B/)).toBeVisible();
    await act(async () => vi.advanceTimersByTimeAsync(2000));
    expect(poll).toHaveBeenCalledTimes(2);
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "添加" })));
    expect(props.onSubmit).toHaveBeenCalledWith(expect.objectContaining(account));
  });

  it("allows browser-only authorization after an unchecked Antigravity probe", async () => {
    probe.mockResolvedValue({ ...loggedOut, engine_kind: "acp", auth_status: "unchecked" });
    start.mockResolvedValue({ ...pending, engine_kind: "acp", interaction: {
      kind: "browser_only", authorize_url: pending.authorize_url, user_code: null,
    } });
    openSubscription("acp");
    expect(await screen.findByText(/尚未确认登录状态/)).toBeVisible();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "重新检测" })).toBeEnabled();
    await act(async () => browserLogin());
    expect(screen.getByRole("link")).toHaveAttribute("href", pending.authorize_url);
    expect(screen.getByRole("status")).toHaveTextContent("等待授权");
    expect(screen.queryByPlaceholderText(/粘贴/)).not.toBeInTheDocument();
  });

  it("cancels pending polls on login replacement and dialog close", async () => {
    const stale = createDeferred<OAuthLoginStart>();
    const poll = respondAt("GET", "/agent/oauth/login/login-1", null).mockReturnValue(stale.promise);
    const replacement = respondAt("GET", "/agent/oauth/login/login-2", null).mockReturnValue(stale.promise);
    start.mockResolvedValueOnce(pending).mockResolvedValue({ ...pending, login_id: "login-2" });
    vi.useFakeTimers();
    const { rerender, props } = openSubscription();
    await act(async () => browserLogin());
    await act(async () => vi.advanceTimersByTimeAsync(2000));
    await act(async () => browserLogin());
    expect(poll.mock.calls[0][0].signal.aborted).toBe(true);
    await act(async () => vi.advanceTimersByTimeAsync(2000));
    expect(replacement).toHaveBeenCalledTimes(1);
    rerender(<AddCredentialModal open={false} {...props} />);
    expect(replacement.mock.calls[0][0].signal.aborted).toBe(true);
    await act(async () => stale.resolve(completed));
    await act(async () => vi.advanceTimersByTimeAsync(4000));
    expect(poll).toHaveBeenCalledTimes(1);
    expect(probe).toHaveBeenCalledTimes(1);
  });

  it.each(["success", "error"])("preserves the current error when an obsolete login returns %s", async (outcome) => {
    const obsolete = createDeferred<OAuthLoginStart>();
    start.mockReturnValueOnce(obsolete.promise).mockResolvedValueOnce({ ...pending, status: "failed", error: "Current error" });
    const { rerender, props } = openSubscription();
    // 模拟退场动画尚未完成就重新打开，保留原表单实例。
    screen.getByRole("dialog").getAnimations = () => [];
    const name = screen.getByLabelText("显示名");
    fireEvent.change(name, { target: { value: "Draft" } });
    browserLogin();
    rerender(<AddCredentialModal open={false} {...props} />);
    rerender(<AddCredentialModal open {...props} />);
    expect(screen.getByLabelText("显示名")).toHaveValue("Draft");
    await act(async () => browserLogin());
    expect(start).toHaveBeenCalledTimes(2);
    await act(async () => {
      if (outcome === "success") obsolete.resolve(pending);
      else obsolete.reject(new Error("Old error"));
    });
    expect(within(screen.getByRole("group", { name: /Claude/ })).getByRole("alert")).toHaveTextContent("Current error");
    expect(screen.queryByPlaceholderText("粘贴授权码或回调网址")).not.toBeInTheDocument();
  });

  it.each(["pending", "failed"])("saves the new login identity while the follow-up probe is %s", async (state) => {
    const recheck = createDeferred<EngineAuthProbe>();
    probe.mockReturnValueOnce(recheck.promise);
    start.mockResolvedValue(completed);
    const submit = vi.fn();
    render(
      <AddCredentialModal
        open
        mode="edit"
        initial={{
          source_kind: "oauth",
          account_ref: "account-A",
          account_label: "Creator A",
          plan_tier: "old",
        }}
        onClose={vi.fn()}
        onSubmit={submit}
      />,
    );
    await act(async () => browserLogin());
    if (state === "failed") await act(async () => recheck.reject(new Error("offline")));
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(submit).toHaveBeenCalledWith(expect.objectContaining(account)));
  });

  it("clears the stale detected account and blocks submission when recheck fails", async () => {
    probe.mockResolvedValueOnce(loggedIn).mockRejectedValueOnce(new Error("probe failed"));
    const { props } = openSubscription();
    expect(await screen.findByText(/已检测到登录账号：Creator B/)).toBeVisible();
    expect(screen.getByRole("button", { name: "添加" })).toBeEnabled();

    await act(async () => fireEvent.click(screen.getByRole("button", { name: "重新检测" })));
    expect(screen.queryByText(/Creator B/)).not.toBeInTheDocument();
    expect(within(screen.getByRole("group", { name: /Claude/ })).getByRole("alert")).toHaveTextContent("probe failed");
    expect(screen.getByRole("button", { name: "添加" })).toBeDisabled();
    expect(props.onSubmit).not.toHaveBeenCalled();
  });

  async function startOverlappingProbes() {
    const older = createDeferred<EngineAuthProbe>();
    const newer = createDeferred<EngineAuthProbe>();
    probe.mockReturnValueOnce(older.promise).mockReturnValueOnce(newer.promise);
    start.mockResolvedValue(completed);
    openSubscription();
    await act(async () => browserLogin());
    expect(probe.mock.calls[0][0].signal.aborted).toBe(true);
    return { older, newer };
  }

  it("ignores an obsolete result arriving after the new probe completes", async () => {
    const { older, newer } = await startOverlappingProbes();
    await act(async () => newer.resolve(loggedIn));
    await act(async () => older.resolve(loggedOut));
    expect(screen.getByText(/已检测到登录账号：Creator B/)).toBeVisible();
    expect(screen.getByRole("button", { name: "重新检测" })).toBeEnabled();
  });
});
