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
    expect(screen.getByText("2 项程序未安装")).toBeVisible();
    expect(screen.queryByText(/已就绪|1\.2\.3/)).not.toBeInTheDocument();
    for (const [name, brand] of [["Claude Code", "Anthropic"], ["Codex", "ChatGPT"], ["Antigravity", "Google"]]) {
      const card = within(screen.getByRole("article", { name }));
      expect(card.getByTestId("lobehub-stub-icon")).toBeVisible();
      expect(card.getByText(`${brand} 订阅账号`)).toBeVisible();
    }
    const acp = within(screen.getByRole("article", { name: "Antigravity" }));
    expect(acp.getByRole("link", { name: /未安装/ })).toHaveAttribute("href", "/app/settings?section=agent-harness");
    await user.click(acp.getByRole("button", { name: "连接账号" }));
    expect(await screen.findByText(/creator@gmail.com/)).toBeVisible();
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "返回" }));
    await user.click(screen.getByRole("button", { name: "供应商模型" }));
    expect(screen.getByRole("link", { name: /去启用供应商/ })).toHaveAttribute("href", "/app/settings?section=providers&cap=text");
    await user.click(screen.getByRole("button", { name: "本地程序" }));
    const registryCall = respondAt("GET", "/agent/acp/registry", () => ({
      entries: [...registryPayload.entries, ...Array.from({ length: 6 }, (_, i) => ({
        ...registryPayload.entries[1], entry_id: `other-${i}`, display_name: `Other ${i}`,
      }))],
    }));
    await user.click(await screen.findByRole("button", { name: "刷新" }));
    await waitFor(() => expect(registryCall).toHaveBeenCalledTimes(1));
    expect(new URL(registryCall.mock.calls[0][0].url).searchParams.get("refresh")).toBe("true");
    const filter = await screen.findByTestId("acp-registry-filter");
    expect(within(screen.getByRole("dialog")).queryByRole("button", { name: "Antigravity" })).not.toBeInTheDocument();
    await user.type(filter, "gem");
    const preset = await screen.findByRole("button", { name: "Gemini CLI (ACP)" });
    await user.click(preset);
    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByText("npm install -g @google/gemini-cli")).toBeVisible();
    expect(dialog.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(dialog.queryByRole("button", { name: /安装/ })).not.toBeInTheDocument();
    expect(dialog.getByDisplayValue("gemini")).toBeVisible();
    expect(dialog.getByDisplayValue("--experimental-acp")).toBeVisible();
    expect(dialog.getByDisplayValue("Gemini CLI (ACP)")).toBeVisible();
    await user.click(dialog.getByRole("button", { name: "返回" }));
    expect(dialog.getByDisplayValue("gem")).toBeVisible();
    expect(dialog.getByRole("button", { name: "Gemini CLI (ACP)" })).toBeVisible();
    expect(dialog.queryByRole("button", { name: "Other 0" })).not.toBeInTheDocument();
    expect(registryCall).toHaveBeenCalledTimes(1);
  });

  it("builds a custom local ACP connection with literal argv array", async () => {
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    render(<AddCredentialModal open initial={{ source_kind: "local_acp" }} onSubmit={onSubmit} onClose={vi.fn()} />);

    expect(screen.queryByText(/默认模型|推理强度|自定义模型|可用模型/)).not.toBeInTheDocument();
    fireEvent.change(screen.getByTestId("acp-command-input"), { target: { value: "/usr/local/bin/my-acp" } });
    fireEvent.click(screen.getByTestId("acp-add-arg"));
    fireEvent.change(screen.getByTestId("acp-arg-input-0"), { target: { value: "--stdio" } });
    fireEvent.click(screen.getByTestId("acp-add-arg"));
    fireEvent.change(screen.getByTestId("acp-arg-input-1"), { target: { value: "$(echo literal)" } });
    fireEvent.change(screen.getByLabelText("显示名"), { target: { value: "My Local ACP" } });

    fireEvent.click(screen.getByRole("button", { name: "添加" }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit.mock.calls[0][0]).not.toHaveProperty("model");
    expect(onSubmit.mock.calls[0][0]).not.toHaveProperty("reasoning_effort");
    expect(onSubmit.mock.calls[0][0].models).toBeUndefined();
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
});
