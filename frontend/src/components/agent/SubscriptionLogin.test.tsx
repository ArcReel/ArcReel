import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";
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
  beforeEach(() => {
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
    vi.spyOn(API, "listAgentProtocols").mockResolvedValue({ protocols: [] });
    vi.spyOn(API, "probeAgentOAuth").mockResolvedValue(loggedOut);
    vi.spyOn(API, "startAgentOAuthLogin").mockResolvedValue(pending);
  });

  afterEach(() => vi.useRealTimers());

  it.each([
    [" http://localhost:4321/callback?code=token ", { callback_url: "http://localhost:4321/callback?code=token" }],
    [" token#state ", { code: "token#state" }],
  ])("submits the pasted value %s in its corresponding field", async (value, field) => {
    const callback = vi.spyOn(API, "completeAgentOAuthCallback").mockResolvedValue(completed);
    openSubscription();
    expect(screen.getByPlaceholderText("Claude 订阅")).toBeVisible();
    browserLogin();
    fireEvent.change(await screen.findByPlaceholderText("粘贴回调 URL 或授权码…"), { target: { value } });
    fireEvent.click(screen.getByRole("button", { name: "完成登录" }));
    expect(callback).toHaveBeenCalledWith("login-1", { engine_kind: "claude_code", ...field });
    await waitFor(() => expect(API.probeAgentOAuth).toHaveBeenCalledTimes(2));
  });

  it("shows the failure reason returned by the start request", async () => {
    vi.mocked(API.startAgentOAuthLogin).mockResolvedValue({ ...pending, status: "failed", error: "Login expired" });
    openSubscription();
    browserLogin();
    expect(await screen.findByRole("alert")).toHaveTextContent("Login expired");
  });

  it("polls until completion then rechecks the account", async () => {
    const poll = vi.spyOn(API, "pollAgentOAuthLogin").mockResolvedValueOnce(pending).mockResolvedValue(completed);
    vi.mocked(API.probeAgentOAuth).mockResolvedValueOnce(loggedOut).mockResolvedValue(loggedIn);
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
    const poll = vi.spyOn(API, "pollAgentOAuthLogin").mockReturnValue(stale.promise);
    vi.mocked(API.startAgentOAuthLogin).mockResolvedValueOnce(pending).mockResolvedValue({ ...pending, login_id: "login-2" });
    vi.useFakeTimers();
    const { rerender, props } = openSubscription();
    await act(async () => browserLogin());
    await act(async () => vi.advanceTimersByTimeAsync(2000));
    await act(async () => browserLogin());
    expect(poll.mock.calls[0][2]?.signal?.aborted).toBe(true);
    await act(async () => vi.advanceTimersByTimeAsync(2000));
    expect(poll.mock.calls[1][0]).toBe("login-2");
    rerender(<AddCredentialModal open={false} {...props} />);
    expect(poll.mock.calls[1][2]?.signal?.aborted).toBe(true);
    await act(async () => stale.resolve(completed));
    await act(async () => vi.advanceTimersByTimeAsync(4000));
    expect(poll).toHaveBeenCalledTimes(2);
    expect(API.probeAgentOAuth).toHaveBeenCalledTimes(1);
  });

  async function startOverlappingProbes() {
    const older = createDeferred<EngineAuthProbe>();
    const newer = createDeferred<EngineAuthProbe>();
    vi.mocked(API.probeAgentOAuth).mockReturnValueOnce(older.promise).mockReturnValueOnce(newer.promise);
    vi.mocked(API.startAgentOAuthLogin).mockResolvedValue(completed);
    openSubscription();
    await act(async () => browserLogin());
    expect(vi.mocked(API.probeAgentOAuth).mock.calls[0][1]?.signal?.aborted).toBe(true);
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
    vi.spyOn(API, "listAgentConnections").mockResolvedValue({ connections: [connection] });
    vi.spyOn(API, "listAgentPresetProviders").mockResolvedValue({ providers: [], custom_sentinel_id: "__custom__" });
    const update = vi.spyOn(API, "updateAgentConnection").mockResolvedValue(connection);
    vi.mocked(API.probeAgentOAuth).mockResolvedValueOnce(loggedOut).mockResolvedValue(loggedIn);
    vi.mocked(API.startAgentOAuthLogin).mockResolvedValue(completed);
    render(<CredentialsSection />);
    fireEvent.click(await screen.findByRole("button", { name: "编辑" }));
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "重新检测" })));
    expect(API.probeAgentOAuth).toHaveBeenCalledWith(scope, { signal: expect.any(AbortSignal) });
    await act(async () => browserLogin());
    expect(API.startAgentOAuthLogin).toHaveBeenCalledWith({ ...scope, mode: "browser" });
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "保存" })));
    expect(update).toHaveBeenCalledWith(42, expect.objectContaining({ ...account, model: "original" }));
  });
});
