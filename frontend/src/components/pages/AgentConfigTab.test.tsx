import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Router } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import "@/i18n";
import { API } from "@/api";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { useAppStore } from "@/stores/app-store";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { AgentConfigTab } from "@/components/pages/AgentConfigTab";
import type { GetSystemConfigResponse } from "@/types";
import type { AgentConnection } from "@/types/agent/agent-connection";

function makeConfigResponse(): GetSystemConfigResponse {
  return {
    settings: {
      default_video_backend: "",
      default_image_backend: "",
      default_text_backend: "",
      text_backend_simple: "",
      text_backend_complex: "",
      video_generate_audio: true,
      video_poll_timeout_seconds: 3600,
      agent_configured: false,
      agent_session_cleanup_delay_seconds: 300,
      agent_max_concurrent_sessions: 5,
    },
    options: {
      video_backends: [],
      image_backends: [],
      text_backends: [],
    },
  };
}

function makeConnection(overrides?: Partial<AgentConnection>): AgentConnection {
  return {
    id: 1,
    auth_mode: "oauth",
    billing_mode: "subscription",
    engine_kind: "claude_code",
    preset_id: null,
    display_name: "Claude Pro 主号",
    account_ref: "claude:acct-1",
    account_label: "creator@example.com",
    plan_tier: "pro",
    cli_path: null,
    cli_args: null,
    state_dir: null,
    model: null,
    is_active: true,
    created_at: "2026-04-21T00:00:00Z",
    ...overrides,
  };
}

function setupBaseMocks(opts?: { credentials?: AgentConnection[] }) {
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue({
    connection_id: null, model: null, reasoning_effort: null, permission_mode: "auto",
    reasoning_efforts_known: false, allowed_reasoning_efforts: [], hide_reasoning_effort: false,
  });
  vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ direct_connections: opts?.credentials ?? [], provider_groups: [] });
  vi.spyOn(API, "getSystemConfig").mockResolvedValue(makeConfigResponse());
  vi.spyOn(API, "listAgentConnections").mockResolvedValue({
    connections: opts?.credentials ?? [],
  });
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [] });
}

function renderSection() {
  const location = memoryLocation({ path: "/app/settings", searchPath: "section=arcreel-agent", record: true });
  render(
    <Router hook={location.hook}>
      <LeaveGuardProvider>
        <AgentConfigTab />
      </LeaveGuardProvider>
    </Router>,
  );
  return location;
}

describe("AgentConfigTab", () => {
  beforeEach(() => {
    useAppStore.setState(useAppStore.getInitialState(), true);
    useConfigStatusStore.setState(useConfigStatusStore.getInitialState(), true);
    vi.restoreAllMocks();
  });

  it("没有可用智能体接入时，在本分区就地提示内嵌 Agent 未配置并引导至供应商配置", async () => {
    setupBaseMocks();
    useConfigStatusStore.setState({ initialized: true, isEmbeddedAgentConfigured: false });
    renderSection();

    expect(await screen.findByRole("note", { name: "ArcReel Agent 尚未配置" })).toBeInTheDocument();
    expect(screen.getByText(/还没有智能体接入/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "供应商配置" })).toHaveAttribute("href", "/app/settings?section=providers");
  });

  it("列出 OAuth 与本地 ACP 直连并展示明确引擎类型", async () => {
    setupBaseMocks({
      credentials: [
        makeConnection(),
        makeConnection({
          id: 2,
          display_name: "My ACP CLI",
          auth_mode: "local_acp",
          engine_kind: "acp",
          preset_id: "acp-custom",
          cli_path: "/usr/local/bin/my-acp",
          cli_args: ["--stdio"],
          account_label: null,
          plan_tier: null,
          is_active: false,
        }),
      ],
    });
    useConfigStatusStore.setState({ initialized: true, isEmbeddedAgentConfigured: true });
    renderSection();

    const oauthItem = await screen.findByRole("listitem", { name: "Claude Pro 主号" });
    expect(within(oauthItem).getByText("Claude Code")).toBeInTheDocument();
    expect(within(oauthItem).getByText("OAuth 订阅直连")).toBeInTheDocument();

    const acpItem = screen.getByRole("listitem", { name: "My ACP CLI" });
    expect(within(acpItem).getByText("本地 ACP 命令")).toBeInTheDocument();
    expect(within(acpItem).getByText("/usr/local/bin/my-acp --stdio")).toBeInTheDocument();
  });

  it("saves a direct connection as the new-session default", async () => {
    const connection = makeConnection();
    setupBaseMocks({ credentials: [connection] });
    const saved = await API.getAgentSessionDefaults();
    vi.spyOn(API, "updateAgentSessionDefaults").mockResolvedValue({ ...saved, connection_id: connection.id });
    const user = userEvent.setup();
    renderSection();
    const section = await screen.findByRole("region", { name: "新会话默认设置" });
    await user.click(within(section).getByTestId("agent-model-switcher-trigger"));
    await user.click(await screen.findByTestId("agent-model-switcher-apply"));
    await waitFor(() => expect(within(section).getByText(connection.display_name)).toBeInTheDocument());
    expect(API.updateAgentSessionDefaults).toHaveBeenCalledWith({ source_kind: "direct", connection_id: connection.id, model: null });
  });

  it("删除智能体接入先经确认，确认后从列表移除", async () => {
    const backup = makeConnection({ id: 2, display_name: "备用订阅", is_active: false });
    setupBaseMocks({ credentials: [makeConnection(), backup] });
    vi.spyOn(API, "deleteAgentConnection").mockImplementation(async () => {
      vi.mocked(API.listAgentConnections).mockResolvedValue({ connections: [makeConnection()] });
    });
    renderSection();
    const user = userEvent.setup();

    const item = await screen.findByRole("listitem", { name: "备用订阅" });
    await user.click(within(item).getByRole("button", { name: "删除" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "删除接入" }));

    await waitFor(() => expect(screen.queryByRole("listitem", { name: "备用订阅" })).not.toBeInTheDocument());
  });
});
