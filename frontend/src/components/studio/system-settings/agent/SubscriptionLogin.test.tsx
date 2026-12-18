import userEvent from "@testing-library/user-event";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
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

function openSubscription() {
  const props = { onSubmit: vi.fn(), onClose: vi.fn() };
  const modal = render(<AddCredentialModal open {...props} />);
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
    await user.type(screen.getByPlaceholderText("粘贴回调 URL 或授权码…"), "abc123");
    await user.click(screen.getByRole("button", { name: "完成登录" }));
    expect(await callback.mock.calls[0][0].json()).toMatchObject({ code: "abc123" });
  });

  it("keeps a rejected callback visible across pending polls until the input changes", async () => {
    vi.useFakeTimers();
    respondAt("POST", "/agent/oauth/login/login-1/callback", null).mockRejectedValue(new Error("Invalid callback"));
    const poll = respondAt("GET", "/agent/oauth/login/login-1", pending);
    openSubscription();
    await act(async () => browserLogin());
    const input = screen.getByPlaceholderText("粘贴回调 URL 或授权码…");
    fireEvent.change(input, { target: { value: "http://localhost:1455/auth/callback?code=wrong" } });
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "完成登录" })));
    expect(screen.getByRole("alert")).toHaveTextContent("Invalid callback");
    await act(async () => vi.advanceTimersByTimeAsync(4100));
    expect(poll).toHaveBeenCalledTimes(2);
    expect(screen.getByRole("alert")).toHaveTextContent("Invalid callback");
    expect(input).toHaveAccessibleDescription("Invalid callback");
    fireEvent.change(input, { target: { value: "new code" } });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(input).not.toBeInvalid();
  });

  it("requires a complete loopback URL for Codex", async () => {
    start.mockResolvedValue({ ...pending, engine_kind: "codex" });
    const callback = respondAt("POST", "/agent/oauth/login/login-1/callback", completed);
    render(<AddCredentialModal open initial={{ engine_kind: "codex", source_kind: "oauth" }} onSubmit={vi.fn()} onClose={vi.fn()} />);
    await act(async () => browserLogin());
    const input = screen.getByPlaceholderText("粘贴完整的 localhost 回调网址");
    const submit = screen.getByRole("button", { name: "完成登录" });
    fireEvent.change(input, { target: { value: "abc" } });
    expect(submit).toBeDisabled();
    const url = "http://localhost:1455/auth/callback?code=abc&state=state";
    fireEvent.change(input, { target: { value: url } });
    await act(async () => fireEvent.click(submit));
    expect(await callback.mock.calls[0][0].json()).toMatchObject({ callback_url: url });
  });

  it("combines probed and custom candidates with an independent new-session default", async () => {
    probe.mockResolvedValue({ ...loggedIn, available_models: [{ id: "fast" }, { modelId: "large" }] });
    const { props } = openSubscription();
    fireEvent.click(await screen.findByRole("button", { name: "fast" }));
    fireEvent.change(screen.getByLabelText("可用模型"), { target: { value: " custom " } });
    fireEvent.click(screen.getByRole("button", { name: "添加模型" }));
    const user = userEvent.setup();
    const choice = screen.getByRole("combobox", { name: "默认模型" });
    await user.click(choice);
    await user.click(await screen.findByRole("option", { name: "custom" }));
    expect(choice).toHaveTextContent("custom");
    fireEvent.click(screen.getByRole("button", { name: "添加" }));
    await waitFor(() => expect(props.onSubmit).toHaveBeenCalledWith(expect.objectContaining({
      model: "custom", models: ["fast", "custom"],
    })));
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
    const first = openSubscription();
    browserLogin();
    first.unmount();
    openSubscription();
    await act(async () => browserLogin());
    await act(async () => {
      if (outcome === "success") obsolete.resolve(pending);
      else obsolete.reject(new Error("Old error"));
    });
    expect(screen.getByRole("alert")).toHaveTextContent("Current error");
    expect(screen.queryByPlaceholderText("粘贴回调 URL 或授权码…")).not.toBeInTheDocument();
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
    expect(screen.getByRole("alert")).toHaveTextContent("probe failed");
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
