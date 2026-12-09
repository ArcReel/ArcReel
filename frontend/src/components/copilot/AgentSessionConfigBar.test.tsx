import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";
import { useAssistantSession } from "@/hooks/useAssistantSession";
import { useAppStore } from "@/stores/app-store";
import { useAssistantStore } from "@/stores/assistant-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { AgentModelOptionsResponse } from "@/types/agent/agent-connection";
import { AgentCopilot } from "./AgentCopilot";

vi.mock("@/hooks/useAssistantSession", () => ({
  useAssistantSession: vi.fn(),
}));

const mockedUseAssistantSession = vi.mocked(useAssistantSession);

const modelOptionsFixture: AgentModelOptionsResponse = {
  direct_connections: [
    {
      id: 1,
      display_name: "Claude Pro",
      auth_mode: "oauth",
      engine_kind: "claude_code",
      billing_mode: "subscription",
      preset_id: null,
      account_label: "creator@example.com",
      plan_tier: "pro",
      model: null,
      cli_path: null,
      is_active: true,
    },
    {
      id: 2,
      display_name: "Codex Sub",
      auth_mode: "oauth",
      engine_kind: "codex",
      billing_mode: "subscription",
      preset_id: null,
      account_label: "codex@example.com",
      plan_tier: "plus",
      model: null,
      cli_path: null,
      is_active: false,
    },
  ],
  provider_groups: [
    {
      vendor_id: "anthropic",
      vendor_name: "Anthropic",
      provider_id: "anthropic",
      provider_name: "Anthropic",
      plan_label: null,
      credential_type: "builtin",
      credential_id: 10,
      credential_label: "Default Key",
      billing_mode: "metered",
      models: [
        {
          model_id: "claude-sonnet-4-6",
          display_name: "Claude Sonnet 4.6",
          default_wire_protocol: "anthropic",
          default_engine_kind: "claude_code",
          engine_options: [
            { engine_kind: "claude_code", wire_protocol: "anthropic" },
            { engine_kind: "pi", wire_protocol: "anthropic" },
          ],
        },
      ],
    },
    {
      vendor_id: "ark",
      vendor_name: "火山方舟",
      provider_id: "ark-coding-plan",
      provider_name: "火山方舟 Coding Plan",
      plan_label: "Coding Plan",
      credential_type: "builtin",
      credential_id: 11,
      credential_label: "Coding Key",
      billing_mode: "subscription",
      models: [
        {
          model_id: "doubao-seed-evolving",
          display_name: "Doubao Seed Evolving",
          default_wire_protocol: "anthropic",
          default_engine_kind: "claude_code",
          engine_options: [
            { engine_kind: "claude_code", wire_protocol: "anthropic" },
            { engine_kind: "pi", wire_protocol: "openai_chat" },
          ],
        },
      ],
    },
  ],
};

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
    vi.spyOn(API, "getAgentModelOptions").mockResolvedValue(modelOptionsFixture);
    vi.spyOn(API, "getAgentModelCapabilities").mockResolvedValue({
      source_kind: "provider",
      connection_id: null,
      provider_id: "anthropic",
      model: "claude-sonnet-4-6",
      effective_model: "claude-sonnet-4-6",
      entry_display_name: "Claude Sonnet 4.6",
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
      retrySessionList: vi.fn().mockResolvedValue(undefined),
      switchSession: vi.fn().mockResolvedValue(undefined),
      deleteSession: vi.fn().mockResolvedValue(true),
      withdrawQueuedMessage: vi.fn().mockResolvedValue(undefined),
      resendQueuedMessage: vi.fn().mockResolvedValue(undefined),
      sendQueuedMessageNow: vi.fn().mockResolvedValue(undefined),
      updateSessionConfig,
    });
  });

  it("lists direct connections with engine badges and unified API models, switching within same engine", async () => {
    const user = userEvent.setup();
    useAssistantStore.setState({
      currentSessionId: "s1",
      sessionStatus: "idle",
      sessionConfig: {
        source_kind: "provider",
        engine_kind: "claude_code",
        connection_id: null,
        provider_id: "anthropic",
        credential_type: "builtin",
        credential_id: 10,
        wire_protocol: "anthropic",
        model: "claude-sonnet-4-6",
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

    await waitFor(() => {
      expect(screen.getByTestId("agent-model-switcher-trigger")).toHaveAccessibleName(/Claude Sonnet 4\.6/);
    });
    await user.click(screen.getByTestId("agent-model-switcher-trigger"));

    expect(await screen.findByTestId("agent-option-direct-1")).toHaveTextContent("Claude Code");
    expect(screen.getByTestId("agent-option-direct-2")).toBeDisabled();

    await user.click(screen.getByTestId("agent-option-model-ark-coding-plan-doubao-seed-evolving"));
    expect(await screen.findByTestId("agent-switch-cache-warning")).toBeInTheDocument();

    await user.click(screen.getByTestId("agent-model-switcher-apply"));
    await waitFor(() => {
      expect(updateSessionConfig).toHaveBeenCalledWith({
        source_kind: "provider",
        provider_id: "ark-coding-plan",
        model: "doubao-seed-evolving",
        wire_protocol: "anthropic",
        engine_kind: "claude_code",
      });
    });
  });

  it("allows secondary engine override on new sessions for multi-engine API models", async () => {
    const user = userEvent.setup();
    useAssistantStore.setState({
      currentSessionId: null,
      sessionStatus: "idle",
      sessionConfig: {
        source_kind: "provider",
        engine_kind: "claude_code",
        connection_id: null,
        provider_id: "anthropic",
        wire_protocol: "anthropic",
        model: "claude-sonnet-4-6",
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
    await user.click(await screen.findByTestId("agent-option-model-ark-coding-plan-doubao-seed-evolving"));
    const engineSelect = await screen.findByTestId("agent-engine-override-select");
    expect(engineSelect).toBeEnabled();
    await user.click(engineSelect);
    await user.click(await screen.findByRole("option", { name: "Pi" }));

    await user.click(screen.getByTestId("agent-model-switcher-apply"));
    await waitFor(() => {
      expect(updateSessionConfig).toHaveBeenCalledWith({
        source_kind: "provider",
        provider_id: "ark-coding-plan",
        model: "doubao-seed-evolving",
        wire_protocol: "openai_chat",
        engine_kind: "pi",
      });
    });
  });

  it("disables switcher controls while running or when queued messages exist", () => {
    useAssistantStore.setState({
      currentSessionId: "s1",
      sessionStatus: "running",
      sessionConfig: {
        source_kind: "direct",
        engine_kind: "claude_code",
        connection_id: 1,
        model: null,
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
        source_kind: "direct",
        engine_kind: "claude_code",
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
        source_kind: "provider",
        engine_kind: "claude_code",
        connection_id: null,
        provider_id: "anthropic",
        credential_type: "builtin",
        credential_id: 99,
        model: "claude-sonnet-4-6",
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
    expect(await screen.findByTestId("agent-option-direct-1")).toBeInTheDocument();
  });
});
