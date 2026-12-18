import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AcpRegistryResponse, EngineAuthProbe } from "@/types/agent/agent-connection";
import userEvent from "@testing-library/user-event";
import { CredentialsSection } from "./CredentialsSection";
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
    respondAt("GET", "/agent/acp/registry", () => registryPayload);
    respondAt("GET", "/agent/oauth/probe", (req) => {
      const engine = new URL(req.url).searchParams.get("engine_kind");
      return engine === "acp" ? agyLoggedIn : claudeLoggedOut;
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("没有供应商时直接展示订阅接入，切换 ACP 后用预置命令和参数打开表单", async () => {
    const user = userEvent.setup();
    respondAt("GET", "/agent/model-options", () => ({ agents: [], provider_groups: [] }));
    respondAt("GET", "/agent/session-defaults", () => ({ permission_mode: "auto" }));
    respondAt("GET", "/agent/cli/status", () => ({ engines: [
      { engine_kind: "codex", installed: true, version: "codex-cli 1.2.3" },
      { engine_kind: "pi", installed: true },
      { engine_kind: "claude_code", installed: false },
      { engine_kind: "acp", installed: false },
    ] }));
    render(<CredentialsSection />);
    await user.click(await screen.findByRole("button", { name: "添加 Agent" }));
    expect(screen.getByText("本机已就绪 1/3")).toBeVisible();
    expect(screen.getByText("已就绪 1.2.3")).toBeVisible();
    const acp = within(screen.getByRole("article", { name: "Antigravity" }));
    expect(acp.getByRole("link", { name: /未安装/ })).toHaveAttribute("href", "/app/settings?section=agent-harness");
    await user.click(acp.getByRole("button", { name: "连接账号" }));
    expect(await screen.findByText(/creator@gmail.com/)).toBeVisible();
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "取消" }));
    await user.click(screen.getByRole("button", { name: "供应商模型" }));
    expect(screen.getByRole("link", { name: /去启用供应商/ })).toHaveAttribute("href", "/app/settings?section=providers&cap=text");
    await user.click(screen.getByRole("button", { name: "本地 ACP 程序" }));
    const preset = await screen.findByRole("button", { name: "Gemini CLI (ACP)" });
    expect(screen.queryByText("Antigravity")).not.toBeInTheDocument();
    await user.click(preset);
    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByDisplayValue("gemini")).toBeVisible();
    expect(dialog.getByDisplayValue("--experimental-acp")).toBeVisible();
    expect(dialog.getByDisplayValue("Gemini CLI (ACP)")).toBeVisible();
  });

  it("builds a custom local ACP connection with literal argv array", async () => {
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    render(<AddCredentialModal open initial={{ source_kind: "local_acp" }} onSubmit={onSubmit} onClose={vi.fn()} />);

    fireEvent.change(screen.getByTestId("acp-command-input"), { target: { value: "/usr/local/bin/my-acp" } });
    fireEvent.click(screen.getByTestId("acp-add-arg"));
    fireEvent.change(screen.getByTestId("acp-arg-input-0"), { target: { value: "--stdio" } });
    fireEvent.click(screen.getByTestId("acp-add-arg"));
    fireEvent.change(screen.getByTestId("acp-arg-input-1"), { target: { value: "$(echo literal)" } });
    fireEvent.change(screen.getByPlaceholderText("本地 ACP Agent"), { target: { value: "My Local ACP" } });

    fireEvent.click(screen.getByRole("button", { name: "添加" }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({
        source_kind: "local_acp",
        engine_kind: "acp",
        preset_id: "acp-custom",
        display_name: "My Local ACP",
        cli_path: "/usr/local/bin/my-acp",
        cli_args: ["--stdio", "$(echo literal)"],
      }),
    );
  });

  it("requires explicit confirmation before installing an unverified ACP registry entry", async () => {
    const registryCall = respondAt("GET", "/agent/acp/registry", () => registryPayload);
    const installCall = respondAt("POST", "/agent/acp/registry/gemini-cli-acp/install", () => ({
      entry_id: "gemini-cli-acp",
      status: "manual_confirmed",
      job_id: null,
      install_hint: "npm install -g @google/gemini-cli",
      allow_silent_auto_update: false,
    }));

    render(
      <AddCredentialModal
        open
        initial={{ source_kind: "local_acp" }}
        registry={registryPayload.entries.filter((e) => e.entry_id !== "antigravity")}
        onSubmit={vi.fn()}
        onClose={vi.fn()}
      />,
    );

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

    const refreshBtn = screen.getByTestId("acp-registry-refresh");
    fireEvent.click(refreshBtn);
    await waitFor(() => expect(registryCall).toHaveBeenCalledTimes(1));
    expect(new URL(registryCall.mock.calls[0][0].url).searchParams.get("refresh")).toBe("true");
  });
});
