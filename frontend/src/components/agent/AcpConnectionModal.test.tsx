import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createDeferred } from "@/test/deferred";
import type { AcpRegistryResponse, EngineAuthProbe } from "@/types/agent-connection";
import { AddCredentialModal } from "./AddCredentialModal";

const agyLoggedIn: EngineAuthProbe = {
  engine_kind: "acp",
  cli_installed: true,
  cli_path: "/usr/local/bin/agy",
  cli_version: "1.5.16",
  logged_in: true,
  auth_method: "oauth-personal",
  account_ref: "google:antigravity:abc123",
  account_label: "creator@gmail.com",
  plan_tier: null,
  state_dir: null,
  limits: [],
  available_models: [],
};

const claudeLoggedOut: EngineAuthProbe = {
  engine_kind: "claude_code",
  cli_installed: true,
  cli_path: "/usr/local/bin/claude",
  cli_version: "2.1.0",
  logged_in: false,
  auth_method: null,
  account_ref: null,
  account_label: null,
  plan_tier: null,
  state_dir: null,
  limits: [],
  available_models: [],
};

const registryPayload: AcpRegistryResponse = {
  entries: [
    {
      entry_id: "antigravity",
      display_name: "Antigravity",
      description: "Google Antigravity CLI",
      icon_key: "Google",
      command: "agy",
      args: ["acp", "--stdio", "--process-per-session"],
      supports_google_oauth: true,
      distribution_policy: "managed_verified",
      has_verified_checksum: true,
      locks_transitive_deps: true,
      allow_silent_auto_update: true,
      requires_explicit_confirmation: false,
      install_hint: "Install agy",
      homepage_url: "https://antigravity.google",
      installed: true,
      resolved_path: "/usr/local/bin/agy",
    },
    {
      entry_id: "gemini-cli-acp",
      display_name: "Gemini CLI (ACP)",
      description: "Dynamic npm package",
      icon_key: "Gemini",
      command: "gemini",
      args: ["--experimental-acp"],
      supports_google_oauth: false,
      distribution_policy: "manual_confirm",
      has_verified_checksum: false,
      locks_transitive_deps: false,
      allow_silent_auto_update: false,
      requires_explicit_confirmation: true,
      install_hint: "npm install -g @google/gemini-cli",
      homepage_url: "https://github.com/google-gemini/gemini-cli",
      installed: false,
      resolved_path: null,
    },
  ],
};

describe("ACP & Antigravity connection modal", () => {
  const routes = new Map<string, (request: Request) => Promise<unknown>>();

  function respondAt(method: string, path: string, handler: (req: Request) => unknown) {
    const fn = vi.fn<(_: Request) => Promise<unknown>>(async (req) => handler(req));
    routes.set(`${method} /api/v1${path}`, fn);
    return fn;
  }

  beforeEach(() => {
    routes.clear();
    vi.stubGlobal("fetch", async (input: string, init: RequestInit) => {
      const request = new Request(new URL(input, "http://localhost"), init);
      const route = routes.get(`${request.method} ${new URL(request.url).pathname}`);
      if (!route) return Response.json({ detail: "Not found" }, { status: 404 });
      return Response.json(await route(request));
    });
    respondAt("GET", "/custom-providers", () => ({ providers: [] }));
    respondAt("GET", "/agent/protocols", () => ({ protocols: [] }));
    respondAt("GET", "/agent/acp/registry", () => registryPayload);
    respondAt("GET", "/agent/oauth/probe", (req) => {
      const engine = new URL(req.url).searchParams.get("engine_kind");
      return engine === "acp" ? agyLoggedIn : claudeLoggedOut;
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("switches to Antigravity (ACP), probes engine_kind=acp, and submits shared ACP connection", async () => {
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    const onClose = vi.fn();
    render(
      <AddCredentialModal open presets={[]} customSentinelId="__custom__" onSubmit={onSubmit} onClose={onClose} />,
    );

    fireEvent.click(screen.getByTestId("auth-mode-subscription"));
    fireEvent.click(screen.getByTestId("sub-engine-antigravity"));

    expect(await screen.findByText(/已检测到登录账号：creator@gmail\.com/)).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "添加" }));

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({
        auth_mode: "subscription",
        billing_mode: "subscription",
        engine_kind: "acp",
        preset_id: "antigravity",
        account_ref: "google:antigravity:abc123",
        account_label: "creator@gmail.com",
      }),
    );
  });

  it("builds a custom local ACP connection with literal argv array", async () => {
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    render(
      <AddCredentialModal open presets={[]} customSentinelId="__custom__" onSubmit={onSubmit} onClose={vi.fn()} />,
    );

    fireEvent.click(screen.getByTestId("auth-mode-subscription"));
    fireEvent.click(screen.getByTestId("sub-engine-acp-local"));

    fireEvent.change(screen.getByTestId("acp-command-input"), { target: { value: "/usr/local/bin/my-acp" } });
    fireEvent.click(screen.getByTestId("acp-add-arg"));
    fireEvent.change(screen.getByTestId("acp-arg-input-0"), { target: { value: "--stdio" } });
    fireEvent.click(screen.getByTestId("acp-add-arg"));
    fireEvent.change(screen.getByTestId("acp-arg-input-1"), { target: { value: "$(echo literal)" } });
    fireEvent.change(screen.getByPlaceholderText("本地 ACP 智能体"), { target: { value: "My Local ACP" } });

    fireEvent.click(screen.getByRole("button", { name: "添加" }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({
        auth_mode: "subscription",
        engine_kind: "acp",
        preset_id: "acp-custom",
        display_name: "My Local ACP",
        cli_path: "/usr/local/bin/my-acp",
        cli_args: ["--stdio", "$(echo literal)"],
      }),
    );
  });

  it.each(["antigravity", "acp-local"])("submits an API key after selecting the %s subscription", async (choice) => {
    respondAt("GET", "/agent/protocols", () => ({
      protocols: [{
        protocol: "anthropic", default_engine_kind: "claude_code", supported_engine_kinds: ["claude_code"],
        available_engine_kinds: ["claude_code"], supports_presets: true,
      }],
    }));
    const onSubmit = vi.fn();
    render(<AddCredentialModal open presets={[]} customSentinelId="__custom__" onSubmit={onSubmit} onClose={vi.fn()} />);

    fireEvent.click(screen.getByTestId("auth-mode-subscription"));
    fireEvent.click(screen.getByTestId(`sub-engine-${choice}`));
    fireEvent.click(screen.getByTestId("auth-mode-api-key"));
    await screen.findByTestId("protocol-chip-anthropic");
    fireEvent.change(screen.getByLabelText(/代理地址/), { target: { value: "https://example.com" } });
    fireEvent.change(screen.getByLabelText(/密钥/), { target: { value: "example-key" } });
    fireEvent.click(screen.getByRole("button", { name: "添加" }));
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ auth_mode: "api_key", preset_id: "__custom__" }));
  });

  it("keeps the selected registry entry's pending install when an earlier install completes", async () => {
    const gemini = registryPayload.entries[1];
    const opencode = { ...gemini, entry_id: "opencode", display_name: "OpenCode", command: "opencode" };
    respondAt("GET", "/agent/acp/registry", () => ({ entries: [gemini, opencode] }));
    const first = createDeferred<void>();
    const second = createDeferred<void>();
    for (const [entry, pending] of [[gemini, first], [opencode, second]] as const) {
      respondAt("POST", `/agent/acp/registry/${entry.entry_id}/install`, async () => {
        await pending.promise;
        return {
          entry_id: entry.entry_id, status: "manual_confirmed", install_hint: `install-${entry.entry_id}`,
          job_id: null, allow_silent_auto_update: false,
        };
      });
    }
    render(<AddCredentialModal open presets={[]} customSentinelId="__custom__" onSubmit={vi.fn()} onClose={vi.fn()} />);
    fireEvent.click(screen.getByTestId("auth-mode-subscription"));
    fireEvent.click(screen.getByTestId("sub-engine-acp-local"));
    for (const entry of [gemini, opencode]) {
      fireEvent.click(await screen.findByTestId(`acp-registry-entry-${entry.entry_id}`));
      fireEvent.click(screen.getByTestId("acp-confirm-unverified"));
      fireEvent.click(screen.getByTestId("acp-install-registry-entry"));
    }
    await act(async () => first.resolve());
    expect(screen.queryByText(/install-gemini-cli-acp/)).not.toBeInTheDocument();
    expect(screen.getByTestId("acp-install-registry-entry")).toBeDisabled();
    await act(async () => second.resolve());
    expect(await screen.findByText(/install-opencode/)).toBeVisible();
    expect(screen.getByTestId("acp-install-registry-entry")).toBeEnabled();
  });

  it("requires explicit confirmation before installing an unverified ACP registry entry", async () => {
    const installCall = respondAt("POST", "/agent/acp/registry/gemini-cli-acp/install", () => ({
      entry_id: "gemini-cli-acp",
      status: "manual_confirmed",
      job_id: null,
      install_hint: "npm install -g @google/gemini-cli",
      allow_silent_auto_update: false,
    }));

    render(
      <AddCredentialModal open presets={[]} customSentinelId="__custom__" onSubmit={vi.fn()} onClose={vi.fn()} />,
    );

    fireEvent.click(screen.getByTestId("auth-mode-subscription"));
    fireEvent.click(screen.getByTestId("sub-engine-acp-local"));

    fireEvent.click(await screen.findByTestId("acp-registry-entry-gemini-cli-acp"));
    const installBtn = screen.getByTestId("acp-install-registry-entry");
    expect(installBtn).toBeDisabled();

    fireEvent.click(screen.getByTestId("acp-confirm-unverified"));
    expect(installBtn).toBeEnabled();
    fireEvent.click(installBtn);

    await waitFor(() => expect(installCall).toHaveBeenCalledTimes(1));
    expect(await installCall.mock.calls[0][0].json()).toEqual({ confirmed: true });
    expect(screen.getByTestId("acp-command-input")).toHaveValue("gemini");
    expect(screen.getByTestId("acp-arg-input-0")).toHaveValue("--experimental-acp");
  });
});
