import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createDeferred } from "@/test/deferred";
import type { AgentConnection, EngineAuthProbe, OAuthLoginStart } from "@/types/agent-connection";
import { AddCredentialModal } from "./AddCredentialModal";
import { CredentialsSection } from "./CredentialsSection";

const loggedOut: EngineAuthProbe = {
  engine_kind: "claude_code", cli_installed: true, cli_path: null, cli_version: null,
  logged_in: false, auth_method: null, account_ref: null, account_label: null, plan_tier: null,
  state_dir: null, limits: [], available_models: [],
};
const account = { account_ref: "account-B", account_label: "Creator B", plan_tier: "pro" };
const loggedIn = { ...loggedOut, ...account, logged_in: true };
const pending: OAuthLoginStart = {
  login_id: "login-1", engine_kind: "claude_code", mode: "browser", status: "pending",
  authorize_url: "https://example.com/authorize", instructions: null,
  account_ref: null, account_label: null, plan_tier: null, error: null,
};
const completed: OAuthLoginStart = { ...pending, ...account, status: "completed" };

function openSubscription() {
  const props = { presets: [], customSentinelId: "__custom__", onSubmit: vi.fn(), onClose: vi.fn() };
  const modal = render(<AddCredentialModal open {...props} />);
  fireEvent.click(screen.getByTestId("auth-mode-subscription"));
  return { ...modal, props };
}

function browserLogin() {
  fireEvent.click(screen.getByRole("button", { name: "打开浏览器登录" }));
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
    respondAt("GET", "/custom-providers", { providers: [] });
    respondAt("GET", "/agent/protocols", { protocols: [] });
    probe = respondAt("GET", "/agent/oauth/probe", loggedOut);
    start = respondAt("POST", "/agent/oauth/login", pending);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it.each([
    [" http://localhost:4321/callback?code=token ", { callback_url: "http://localhost:4321/callback?code=token" }],
    [" token#state ", { code: "token#state" }],
  ])("submits the pasted value %s in its corresponding field", async (value, field) => {
    probe.mockResolvedValueOnce(loggedOut).mockResolvedValue(loggedIn);
    const callback = respondAt("POST", "/agent/oauth/login/login-1/callback", completed);
    openSubscription();
    expect(screen.getByPlaceholderText("Claude 订阅")).toBeVisible();
    browserLogin();
    fireEvent.change(await screen.findByPlaceholderText("粘贴回调 URL 或授权码…"), { target: { value } });
    fireEvent.click(screen.getByRole("button", { name: "完成登录" }));
    expect(await screen.findByText(/已检测到登录账号：Creator B/)).toBeVisible();
    expect(await callback.mock.calls[0][0].json()).toEqual({ engine_kind: "claude_code", ...field });
  });

  it("shows the failure reason returned by the start request", async () => {
    start.mockResolvedValue({ ...pending, status: "failed", error: "Login expired" });
    openSubscription();
    browserLogin();
    expect(await screen.findByRole("alert")).toHaveTextContent("Login expired");
  });

  it("polls until completion then rechecks the account", async () => {
    const poll = respondAt("GET", "/agent/oauth/login/login-1", completed).mockResolvedValueOnce(pending);
    probe.mockResolvedValueOnce(loggedOut).mockResolvedValue(loggedIn);
    vi.useFakeTimers();
    openSubscription();
    await act(async () => browserLogin());
    await act(async () => vi.advanceTimersByTimeAsync(2000));
    expect(poll).toHaveBeenCalledTimes(1);
    await act(async () => vi.advanceTimersByTimeAsync(2000));
    expect(screen.getByText(/已检测到登录账号：Creator B/)).toBeVisible();
    expect(screen.getByRole("button", { name: "添加" })).toBeEnabled();
    await act(async () => vi.advanceTimersByTimeAsync(4000));
    expect(poll).toHaveBeenCalledTimes(2);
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

  it("keeps the new login busy when a request from the previous auth mode settles", async () => {
    const obsolete = createDeferred<OAuthLoginStart>();
    const current = createDeferred<OAuthLoginStart>();
    start.mockReturnValueOnce(obsolete.promise).mockReturnValueOnce(current.promise);
    openSubscription();
    browserLogin();
    fireEvent.click(screen.getByTestId("auth-mode-api-key"));
    fireEvent.click(screen.getByTestId("auth-mode-subscription"));
    browserLogin();
    await act(async () => obsolete.resolve(completed));
    expect(screen.getByRole("button", { name: "打开浏览器登录" })).toBeDisabled();
    expect(screen.queryByText(/Creator B/)).not.toBeInTheDocument();
    await act(async () => current.resolve({ ...pending, status: "failed", error: "Current error" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Current error");
  });

  it.each(["success", "error"])("preserves the current error when an obsolete login returns %s", async (outcome) => {
    const obsolete = createDeferred<OAuthLoginStart>();
    start.mockReturnValueOnce(obsolete.promise).mockResolvedValueOnce({ ...pending, status: "failed", error: "Current error" });
    openSubscription();
    browserLogin();
    fireEvent.click(screen.getByTestId("auth-mode-api-key"));
    fireEvent.click(screen.getByTestId("auth-mode-subscription"));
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
    render(<AddCredentialModal open mode="edit" initial={{
      auth_mode: "subscription", account_ref: "account-A", account_label: "Creator A", plan_tier: "old",
    }} presets={[]} customSentinelId="__custom__" onClose={vi.fn()} onSubmit={submit} />);
    await act(async () => browserLogin());
    if (state === "failed") await act(async () => recheck.reject(new Error("offline")));
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(submit).toHaveBeenCalledWith(expect.objectContaining(account)));
  });

  it("offers login again when the completed login is followed by a logged-out probe", async () => {
    start.mockResolvedValue(completed);
    openSubscription();
    await act(async () => browserLogin());
    expect(screen.getByRole("button", { name: "打开浏览器登录" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "添加" })).toBeDisabled();
    expect(screen.queryByText(/Creator B/)).not.toBeInTheDocument();

    probe.mockRejectedValueOnce(new Error("offline"));
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "重新检测" })));
    expect(screen.getByRole("button", { name: "添加" })).toBeDisabled();
    expect(screen.queryByText(/Creator B/)).not.toBeInTheDocument();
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

  it("keeps probing while a newer probe is pending", async () => {
    const { older, newer } = await startOverlappingProbes();
    await act(async () => older.resolve(loggedOut));
    expect(screen.getByRole("button", { name: "重新检测" })).toBeDisabled();
    await act(async () => newer.resolve(loggedIn));
    expect(screen.getByRole("button", { name: "重新检测" })).toBeEnabled();
  });

  it("ignores an obsolete result arriving after the new probe completes", async () => {
    const { older, newer } = await startOverlappingProbes();
    await act(async () => newer.resolve(loggedIn));
    await act(async () => older.resolve(loggedOut));
    expect(screen.getByText(/已检测到登录账号：Creator B/)).toBeVisible();
    expect(screen.getByRole("button", { name: "重新检测" })).toBeEnabled();
  });

  it("edits a subscription in its own CLI context and saves the rechecked identity", async () => {
    const scope = { cli_path: "/opt/claude", state_dir: "/profiles/account", engine_kind: "claude_code" };
    const connection: AgentConnection = {
      ...scope, id: 42, display_name: "Existing", auth_mode: "subscription", billing_mode: "subscription",
      account_ref: "account-A", account_label: "Creator A", plan_tier: "max", protocol: null,
      engine_override: false, preset_id: null, icon_key: null, base_url: null, api_key_masked: null,
      model: "original", haiku_model: null, sonnet_model: null, opus_model: null, subagent_model: null,
      multiplier: 1, tiers: [], is_active: true, created_at: null,
    };
    respondAt("GET", "/agent/connections", { connections: [connection] });
    respondAt("GET", "/agent/preset-providers", { providers: [], custom_sentinel_id: "__custom__" });
    const update = respondAt("PATCH", "/agent/connections/42", connection);
    probe.mockResolvedValueOnce(loggedOut).mockResolvedValue(loggedIn);
    start.mockResolvedValue({ ...completed, account_label: "Login label" });
    render(<CredentialsSection />);
    fireEvent.click(await screen.findByRole("button", { name: "编辑" }));
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "重新检测" })));
    expect(Object.fromEntries(new URL(probe.mock.calls[0][0].url).searchParams)).toEqual(scope);
    await act(async () => browserLogin());
    expect(await start.mock.calls[0][0].json()).toEqual({ ...scope, mode: "browser" });
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "保存" })));
    expect(await update.mock.calls[0][0].json()).toMatchObject({ ...account, model: "original" });
  });
});
