import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";
import { useAssistantSession } from "@/hooks/useAssistantSession";
import { useAppStore } from "@/stores/app-store";
import { useAssistantStore } from "@/stores/assistant-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { AgentConnection } from "@/types/agent-connection";
import { AgentCopilot } from "./AgentCopilot";

vi.mock("@/hooks/useAssistantSession", () => ({
  useAssistantSession: vi.fn(),
}));

const mockedUseAssistantSession = vi.mocked(useAssistantSession);

function makeCredential(id: number, displayName: string, model: string, isActive = false): AgentConnection {
  return {
    id,
    auth_mode: "api_key",
    billing_mode: "metered",
    protocol: "anthropic",
    engine_kind: "claude_code",
    engine_override: false,
    preset_id: "__custom__",
    display_name: displayName,
    icon_key: null,
    base_url: `https://gw-${id}.example`,
    api_key_masked: "sk-***",
    account_ref: null,
    account_label: null,
    plan_tier: null,
    cli_path: null,
    state_dir: null,
    model,
    haiku_model: null,
    sonnet_model: null,
    opus_model: null,
    subagent_model: null,
    multiplier: 1,
    tiers: [],
    is_active: isActive,
    created_at: "2026-01-01T00:00:00Z",
  };
}

describe("AgentCopilot session config switcher", () => {
  const sendMessage = vi.fn().mockResolvedValue(true);
  const updateSessionConfig = vi.fn().mockResolvedValue(true);

  beforeEach(() => {
    useAssistantStore.setState(useAssistantStore.getInitialState(), true);
    useProjectsStore.setState(useProjectsStore.getInitialState(), true);
    useAppStore.setState(useAppStore.getInitialState(), true);
    vi.restoreAllMocks();
    sendMessage.mockClear().mockResolvedValue(true);
    updateSessionConfig.mockClear().mockResolvedValue(true);

    useProjectsStore.getState().setCurrentProject("demo", null);
    vi.spyOn(API, "listAgentConnections").mockResolvedValue({
      connections: [
        makeCredential(1, "网关 A", "shared-model", true),
        makeCredential(2, "网关 B", "alt-model", false),
      ],
    });
    vi.spyOn(API, "listAgentPresetProviders").mockResolvedValue({ providers: [], custom_sentinel_id: "__custom__" });
    vi.spyOn(API, "getAgentModelCapabilities").mockResolvedValue({
      connection_id: 1,
      model: "shared-model",
      effective_model: "shared-model",
      entry_display_name: "Shared",
      reasoning_efforts_known: false,
      allowed_reasoning_efforts: ["off", "low", "medium", "high", "xhigh", "max"],
      hide_reasoning_effort: false,
    });

    mockedUseAssistantSession.mockReturnValue({
      sendMessage,
      rewriteMessage: vi.fn().mockResolvedValue(true),
      branchFromSummary: vi.fn().mockResolvedValue(true),
      answerQuestion: vi.fn().mockResolvedValue(undefined),
      respondApproval: vi.fn().mockResolvedValue(undefined),
      interrupt: vi.fn().mockResolvedValue(undefined),
      createNewSession: vi.fn(),
      switchSession: vi.fn().mockResolvedValue(undefined),
      deleteSession: vi.fn().mockResolvedValue(true),
      withdrawQueuedMessage: vi.fn().mockResolvedValue(undefined),
      resendQueuedMessage: vi.fn().mockResolvedValue(undefined),
      sendQueuedMessageNow: vi.fn().mockResolvedValue(undefined),
      updateSessionConfig,
    });
  });

  it("shows cache rebuild warning before applying a model switch and cross-provider notice on credential switch", async () => {
    const user = userEvent.setup();
    useAssistantStore.setState({
      currentSessionId: "s1",
      sessionStatus: "idle",
      sessionConfig: {
        connection_id: 1,
        model: "shared-model",
        reasoning_effort: null,
        connection_missing: false,
        reasoning_efforts_known: false,
        allowed_reasoning_efforts: ["off", "low", "medium", "high", "xhigh", "max"],
        hide_reasoning_effort: false,
        permission_mode: "full-access",
        account_changed: false,
        archived_readonly: false,
        capabilities: null,
      },
    });
    render(<AgentCopilot />);

    expect(screen.getByTestId("agent-model-switcher-trigger")).toHaveAccessibleName(/shared-model/);
    await user.click(screen.getByTestId("agent-model-switcher-trigger"));
    const modelInput = await screen.findByLabelText("主对话模型");
    await user.clear(modelInput);
    await user.type(modelInput, "new-model");

    const warning = await screen.findByTestId("agent-switch-cache-warning");
    expect(warning).toHaveTextContent("上下文缓存将重建，费用可能增加");
    expect(updateSessionConfig).not.toHaveBeenCalled();

    await user.click(screen.getByTestId("agent-connection-select"));
    await user.click(await screen.findByRole("option", { name: "网关 B" }));
    expect(screen.getByTestId("agent-switch-cache-warning")).toHaveTextContent(
      "继续对话会将既有对话上下文发送至所选服务",
    );

    await user.click(screen.getByTestId("agent-model-switcher-apply"));
    await waitFor(() => {
      expect(updateSessionConfig).toHaveBeenCalledWith({
        connection_id: 2,
        model: "alt-model",
      });
    });
  });

  it("disables switcher controls while running or when queued messages exist", () => {
    useAssistantStore.setState({
      currentSessionId: "s1",
      sessionStatus: "running",
      sessionConfig: {
        connection_id: 1,
        model: "shared-model",
        reasoning_effort: null,
        connection_missing: false,
        reasoning_efforts_known: false,
        allowed_reasoning_efforts: ["off", "low", "medium", "high", "xhigh", "max"],
        hide_reasoning_effort: false,
        permission_mode: "full-access",
        account_changed: false,
        archived_readonly: false,
        capabilities: null,
      },
    });
    const { rerender } = render(<AgentCopilot />);

    expect(screen.getByTestId("agent-model-switcher-trigger")).toBeDisabled();
    expect(screen.getByTestId("agent-reasoning-effort-select")).toBeDisabled();

    useAssistantStore.setState({
      sessionStatus: "idle",
      queuedMessages: [{ id: "q-1", content: [{ type: "text", text: "排队消息" }], state: "queued" }],
    });
    rerender(<AgentCopilot />);

    expect(screen.getByTestId("agent-model-switcher-trigger")).toBeDisabled();
    expect(screen.getByTestId("agent-reasoning-effort-select")).toBeDisabled();
  });

  it("hides reasoning effort selector when the model is known to not support explicit efforts", () => {
    useAssistantStore.setState({
      currentSessionId: "s1",
      sessionStatus: "idle",
      sessionConfig: {
        connection_id: 1,
        model: "plain-model",
        reasoning_effort: null,
        connection_missing: false,
        reasoning_efforts_known: true,
        allowed_reasoning_efforts: [],
        hide_reasoning_effort: true,
        permission_mode: "full-access",
        account_changed: false,
        archived_readonly: false,
        capabilities: null,
      },
    });
    render(<AgentCopilot />);

    expect(screen.queryByTestId("agent-reasoning-effort-select")).not.toBeInTheDocument();
  });

  it("blocks sending and guides re-selection when the session's credential was deleted", async () => {
    const user = userEvent.setup();
    useAssistantStore.setState({
      currentSessionId: "s1",
      sessionStatus: "idle",
      sessionConfig: {
        connection_id: 99,
        model: "shared-model",
        reasoning_effort: null,
        connection_missing: true,
        reasoning_efforts_known: false,
        allowed_reasoning_efforts: ["off", "low", "medium", "high", "xhigh", "max"],
        hide_reasoning_effort: false,
        permission_mode: "full-access",
        account_changed: false,
        archived_readonly: false,
        capabilities: null,
      },
    });
    render(<AgentCopilot />);

    expect(screen.getByTestId("agent-connection-missing-banner")).toHaveTextContent(/智能体接入已被删除/);
    await user.type(screen.getByRole("combobox", { name: "Agent 输入" }), "保留的草稿");
    expect(screen.getByRole("button", { name: "发送消息" })).toBeDisabled();
    expect(sendMessage).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "重新选择" }));
    expect(await screen.findByTestId("agent-connection-select")).toBeInTheDocument();
  });

  it("preserves user draft text when a session config switch fails", async () => {
    const user = userEvent.setup();
    updateSessionConfig.mockResolvedValueOnce(false);
    useAssistantStore.setState({
      currentSessionId: "s1",
      sessionStatus: "idle",
      sessionConfig: {
        connection_id: 1,
        model: "shared-model",
        reasoning_effort: null,
        connection_missing: false,
        reasoning_efforts_known: false,
        allowed_reasoning_efforts: ["off", "low", "medium", "high", "xhigh", "max"],
        hide_reasoning_effort: false,
        permission_mode: "full-access",
        account_changed: false,
        archived_readonly: false,
        capabilities: null,
      },
    });
    render(<AgentCopilot />);

    const input = screen.getByRole("combobox", { name: "Agent 输入" });
    await user.type(input, "切模型失败也不能丢的草稿");
    await user.click(screen.getByTestId("agent-reasoning-effort-select"));
    await user.click(await screen.findByRole("option", { name: "超高" }));

    await waitFor(() => {
      expect(updateSessionConfig).toHaveBeenCalledWith({ reasoning_effort: "xhigh" });
    });
    expect(input).toHaveValue("切模型失败也不能丢的草稿");
  });

  it("opens popover pre-populated with a non-active session credential without false warning", async () => {
    const user = userEvent.setup();
    useAssistantStore.setState({
      currentSessionId: "s-nonactive",
      sessionStatus: "idle",
      sessionConfig: {
        connection_id: 2,
        model: "limited-model",
        reasoning_effort: null,
        connection_missing: false,
        reasoning_efforts_known: true,
        allowed_reasoning_efforts: ["low", "high"],
        hide_reasoning_effort: false,
        permission_mode: "full-access",
        account_changed: false,
        archived_readonly: false,
        capabilities: null,
      },
    });
    render(<AgentCopilot />);

    await user.click(screen.getByTestId("agent-model-switcher-trigger"));
    expect(await screen.findByTestId("agent-connection-select")).toHaveTextContent("网关 B");
    expect(screen.getByRole("combobox", { name: "主对话模型" })).toHaveValue("limited-model");
    expect(screen.queryByTestId("agent-switch-cache-warning")).not.toBeInTheDocument();
  });

  it("keeps the model picker open with draft selection when apply fails while switching", async () => {
    const user = userEvent.setup();
    let resolveSwitch!: (ok: boolean) => void;
    updateSessionConfig.mockImplementationOnce(
      () =>
        new Promise<boolean>((resolve) => {
          useAssistantStore.setState({ switchingConfig: true });
          resolveSwitch = (ok) => {
            useAssistantStore.setState({ switchingConfig: false });
            resolve(ok);
          };
        }),
    );
    useAssistantStore.setState({
      currentSessionId: "s-keep-draft",
      sessionStatus: "idle",
      sessionConfig: {
        connection_id: 1,
        model: "shared-model",
        reasoning_effort: null,
        connection_missing: false,
        reasoning_efforts_known: false,
        allowed_reasoning_efforts: ["off", "low", "medium", "high", "xhigh", "max"],
        hide_reasoning_effort: false,
        permission_mode: "full-access",
        account_changed: false,
        archived_readonly: false,
        capabilities: null,
      },
    });
    render(<AgentCopilot />);

    await user.click(screen.getByTestId("agent-model-switcher-trigger"));
    await user.click(await screen.findByTestId("agent-connection-select"));
    await user.click(await screen.findByRole("option", { name: "网关 B" }));
    const modelInput = screen.getByLabelText("主对话模型");
    fireEvent.change(modelInput, { target: { value: "custom-draft-model" } });
    expect(modelInput).toHaveValue("custom-draft-model");
    await user.click(screen.getByTestId("agent-model-switcher-apply"));

    expect(screen.getByTestId("agent-connection-select")).toHaveTextContent("网关 B");
    expect(screen.getByLabelText("主对话模型")).toHaveValue("custom-draft-model");
    resolveSwitch(false);

    await waitFor(() => {
      expect(screen.getByTestId("agent-model-switcher-apply")).toBeEnabled();
    });
    expect(screen.getByTestId("agent-connection-select")).toHaveTextContent("网关 B");
    expect(screen.getByLabelText("主对话模型")).toHaveValue("custom-draft-model");
  });
});
