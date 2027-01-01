import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { createDeferred } from "@/test/deferred";
import { API } from "@/api";
import { ProviderSection } from "@/components/studio/system-settings/ProviderSection";
import { useHarnessStatusStore } from "@/stores/harness-status-store";
import { useConfigStatusStore } from "@/stores/config-status-store";
import type { AgentSessionDefaultsResponse } from "@/types";
import type { Agent, AgentProviderGroup } from "@/types/agent/agent-connection";
import { CredentialsSection } from "./CredentialsSection";

afterEach(() => useHarnessStatusStore.getState().reset());

const defaults: AgentSessionDefaultsResponse = {
  agent_id: 11, provider_id: "custom-37", model: "model-x", engine_kind: "claude_code", wire_protocol: "anthropic",
  permission_mode: "auto", reasoning_effort: null, reasoning_efforts_known: true, allowed_reasoning_efforts: ["low", "high"], hide_reasoning_effort: false,
};
const first: Agent = {
  id: 11, display_name: "#37 Twin", source_kind: "provider", provider_id: "custom-37", engine_kind: "claude_code",
  wire_protocol: null, billing_mode: "metered", models: null, eligible_models: ["model-x"],
  health_status: "ready", preset_id: null, account_ref: null, account_label: null,
  plan_tier: null, cli_path: null, state_dir: null, created_at: null, is_default: true,
};
const second: Agent = { ...first, wire_protocol: "openai_chat", id: 12, display_name: "#8 Twin", provider_id: "custom-8", is_default: false,
  engine_kind: "pi", models: ["model-y"], eligible_models: ["model-y"] };

it("同名方案在供应商导航和添加 Agent 中按稳定编号区分，选中后按 ID 保存并显示默认来源", async () => {
  const user = userEvent.setup();
  const providers = [37, 8, 19].map((id) => ({
    id, display_name: id === 19 ? "Solo" : "Twin", discovery_format: "openai" as const,
    base_url: "https://example.invalid", api_key_masked: "", models: [], created_at: "",
    image_max_workers: null, video_max_workers: null, audio_max_workers: null,
  }));
  vi.spyOn(useConfigStatusStore.getState(), "refresh").mockResolvedValue();
  vi.spyOn(API, "getProviders").mockResolvedValue({ providers: [] });
  vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers });
  vi.spyOn(API, "listEndpointCatalog").mockResolvedValue({ endpoints: [] });
  const navigation = render(<ProviderSection />);
  expect(await screen.findByRole("link", { name: /#8 Twin/ })).toHaveAttribute("href", expect.stringContaining("custom=8"));
  expect(screen.getByText("Solo")).toBeVisible();
  navigation.unmount();

  const groups = providers.map(({ id, display_name }): AgentProviderGroup => ({
    vendor_id: `custom-${id}`, vendor_name: display_name, provider_id: `custom-${id}`, provider_name: display_name,
    credential_type: "custom", credential_id: id, plan_label: null, credential_label: null, billing_mode: "metered",
    models: [{
      model_id: "model-x", display_name: "Model X", default_engine_kind: "claude_code", default_wire_protocol: "anthropic",
      engine_options: [{ engine_kind: "claude_code", wire_protocol: "anthropic" }],
    }],
  }));
  groups[1].models.push({
    model_id: "model-y", display_name: "Model Y", default_engine_kind: "pi", default_wire_protocol: "openai_chat",
    engine_options: [
      { engine_kind: "codex", wire_protocol: "openai_responses" },
      { engine_kind: "pi", wire_protocol: "openai_chat" },
    ],
  });
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [] });
  vi.spyOn(API, "getAgentModelOptions").mockResolvedValueOnce({ agents: [first], provider_groups: groups }).mockResolvedValue({ agents: [second, first], provider_groups: groups });
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue(defaults);
  const save = vi.spyOn(API, "createAgent").mockResolvedValue(second);

  render(<CredentialsSection />);
  expect(screen.getByRole("status", { name: "加载中…" })).toHaveAttribute("aria-busy", "true");
  expect(within(await screen.findByRole("article", { name: "#37 Twin" })).getByText("默认")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "添加 Agent" }));
  expect(screen.getByRole("dialog", { name: "添加 Agent" })).toBeVisible();
  expect(screen.getByRole("button", { name: "供应商模型", pressed: true })).not.toHaveTextContent("3 个供应商");
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.queryByText(/默认模型|推理强度|限制可用模型|全部模型/)).not.toBeInTheDocument();
  expect(dialog.queryByRole("radiogroup", { name: "Harness" })).not.toBeInTheDocument();
  expect(dialog.getByText(/全部 1 个模型/)).toHaveTextContent("Anthropic");
  const choice = screen.getByRole("combobox", { name: "供应商" });
  await user.click(choice);
  await user.click(await screen.findByRole("option", { name: "#8 Twin" }));
  expect(choice).toHaveTextContent("#8 Twin");
  expect(screen.getByRole("radio", { name: /Pi/, checked: true })).toBeVisible();
  expect(screen.getByRole("note")).not.toHaveTextContent("选择 Pi");
  await user.click(screen.getByRole("button", { name: "添加" }));
  expect(save).toHaveBeenCalledWith({ provider_id: "custom-8", display_name: "#8 Twin", engine_kind: "pi", wire_protocol: null, source_kind: "provider" });
  expect(await screen.findByRole("heading", { name: "#8 Twin" })).toBeVisible();
  const selected = screen.getByRole("article", { name: "#8 Twin" });
  const firstRow = screen.getByRole("article", { name: "#37 Twin" });
  expect(selected).toHaveTextContent("#8 Twin · Pi · 1 个模型");
  expect(firstRow).not.toHaveTextContent("推理");
  expect(firstRow).toHaveTextContent("#37 Twin · Claude Code · 1 个模型");
  expect(within(firstRow).getByRole("button", { name: "发送测试消息" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "我的 Agent · 2" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "新会话" }).compareDocumentPosition(firstRow))
    .toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  const send = vi.spyOn(API, "streamTestAgent").mockImplementation(async () => {});
  await user.click(within(selected).getByRole("button", { name: "发送测试消息" }));
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  expect(send).toHaveBeenCalledWith(12, expect.anything());
  const { onDelta, onDone } = send.mock.calls[0][1];
  act(() => onDelta("Model "));
  expect(await within(selected).findByText("Model")).toBeVisible();
  act(() => onDelta("Y OK"));
  expect(await within(selected).findByText("Model Y OK")).toBeVisible();
  expect(within(firstRow).queryByRole("status")).not.toBeInTheDocument();
  expect(selected.parentElement).toHaveClass("items-start");
  act(() => onDone({ overall: "ok", reply: "Model Y OK", latency_ms: 1234, error: null, diagnosis: null }));
  expect(await within(selected).findByText("已连通 · 1.2s")).toBeVisible();
  expect(within(selected).getByRole("status")).toHaveTextContent("Model Y OK");
  await user.click(within(selected).getByRole("button", { name: "关闭" }));
  expect(within(selected).queryByRole("status")).not.toBeInTheDocument();
  await user.click(within(selected).getByRole("button", { name: /更多操作/ }));
  expect(await screen.findByRole("menuitem", { name: "设为默认" })).toBeVisible();
  await user.click(screen.getByRole("menuitem", { name: "编辑" }));
  expect(screen.getByRole("dialog", { name: "编辑 Agent" })).toBeVisible();
  expect(screen.getByText("限制可用模型")).toBeVisible();
  expect(screen.getByRole("button", { name: "Model Y", pressed: true })).toBeVisible();
  expect(within(screen.getByRole("dialog")).queryByText(/默认模型|推理强度/)).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "管理接入方案" })).toHaveAttribute("href", expect.stringContaining("custom=8"));
  const update = vi.spyOn(API, "updateAgent").mockResolvedValue(second);
  await user.type(screen.getByLabelText("显示名"), " 2");
  await user.click(screen.getByRole("button", { name: "保存" }));
  expect(update).toHaveBeenCalledWith(12, { display_name: "#8 Twin 2" });

  await user.click(within(await screen.findByRole("article", { name: "#8 Twin" })).getByRole("button", { name: /更多操作/ }));
  await user.click(await screen.findByRole("menuitem", { name: "编辑" }));
  await user.click(screen.getByRole("radio", { name: /Claude Code/ }));
  expect(screen.queryByRole("button", { name: "Model Y" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Model X" }));
  await user.click(screen.getByRole("button", { name: "保存" }));
  expect(update).toHaveBeenLastCalledWith(12, {
    engine_kind: "claude_code", wire_protocol: null, models: ["model-x"],
  });
});

const alternative: AgentProviderGroup = {
  vendor_id: "anthropic", vendor_name: "Anthropic", provider_id: "anthropic", provider_name: "Anthropic",
  credential_type: "builtin", credential_id: 2, plan_label: null, credential_label: null, billing_mode: "metered",
  models: [{
    model_id: "claude", display_name: "Claude", default_engine_kind: "claude_code", default_wire_protocol: "anthropic",
    engine_options: [{ engine_kind: "claude_code", wire_protocol: "anthropic" }],
  }],
};

const missing = {
  engine_kind: "claude_code", display_name: "Claude Code", installed: false, can_install: true,
  resolved_source: "none", resolved_path: null, real_path: null, explicit_path: null, version: null, manual_install_hint: "",
} as const;
const install = { id: "install-1", action: "install", phase: "download", error: null } as const;

it("首次配置没有已安装的 Harness 时提示可提前准备，订阅入口可安装并连接", async () => {
  const user = userEvent.setup();
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [missing] });
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue(defaults);
  vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ agents: [], provider_groups: [] });
  render(<CredentialsSection />);

  expect(await screen.findByText(/尚未安装任何 Harness/)).toHaveTextContent(/接入时可一键安装/);
  expect(screen.getByRole("link", { name: /前往准备/ })).toHaveAttribute("href", "/app/settings?section=agent-harness");
  expect(screen.getByRole("img", { name: "Claude Code" })).toHaveAccessibleDescription("未安装");
  await user.click(screen.getByRole("button", { name: "直接接入" }));
  const card = within(screen.getByRole("article", { name: "Claude Code" }));
  expect(card.getByRole("button", { name: "安装并连接" })).toBeEnabled();
  expect(card.getByRole("link", { name: /未安装/ })).toHaveAttribute("href", "/app/settings?section=agent-harness");
});

it("供应商接入可安装未就绪的 Harness，仅在安装中禁用添加，完成后清除提示", async () => {
  const user = userEvent.setup();
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValueOnce({ engines: [missing] })
    .mockResolvedValue({ engines: [{ ...missing, installed: true }] });
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue(defaults);
  vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ agents: [], provider_groups: [alternative] });
  const start = vi.spyOn(API, "startAgentCliJob").mockResolvedValue(install);
  vi.spyOn(API, "getAgentCliJob").mockResolvedValue({ ...install, phase: "completed" });
  render(<CredentialsSection />);

  await user.click(await screen.findByRole("button", { name: "添加供应商 Agent" }));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getByText("未安装")).toBeVisible();
  const add = dialog.getByRole("button", { name: "添加" });
  expect(add).toBeEnabled();
  await user.click(dialog.getByRole("button", { name: "安装 Claude Code" }));
  expect(start).toHaveBeenCalledWith("claude_code", "install");
  expect(await dialog.findByText("正在下载")).toBeVisible();
  expect(add).toBeDisabled();
  await waitFor(() => expect(dialog.queryByText("未安装")).not.toBeInTheDocument(), { timeout: 3000 });
  expect(add).toBeEnabled();
});

it("同一 Harness 的故障卡片共用安装进度，完成后就地恢复测试按钮", async () => {
  const user = userEvent.setup();
  const other = { ...second, engine_kind: "claude_code" };
  const agents = [first, other];
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValueOnce({ engines: [missing] })
    .mockResolvedValue({ engines: [{ ...missing, installed: true }] });
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue(defaults);
  vi.spyOn(API, "getAgentModelOptions").mockResolvedValueOnce({
    agents: agents.map(agent => ({ ...agent, health_status: "engine_unavailable" })), provider_groups: [],
  }).mockResolvedValue({ agents, provider_groups: [] });
  vi.spyOn(useConfigStatusStore.getState(), "refresh").mockResolvedValue();
  vi.spyOn(API, "startAgentCliJob").mockResolvedValue(install);
  const poll = vi.spyOn(API, "getAgentCliJob").mockResolvedValue({ ...install, phase: "completed" });
  render(<CredentialsSection />);

  const card = within(await screen.findByRole("article", { name: first.display_name }));
  const shared = within(screen.getByRole("article", { name: other.display_name }));
  await user.click(card.getByRole("button", { name: "安装 Claude Code" }));
  expect(await shared.findByText("正在下载")).toBeVisible();
  expect(shared.getByRole("button", { name: "取消" })).toBeEnabled();
  expect(await card.findByRole("button", { name: "发送测试消息" }, { timeout: 3000 })).toBeVisible();
  expect(shared.getByRole("button", { name: "发送测试消息" })).toBeVisible();
  expect(poll).toHaveBeenCalledOnce();
});

it("混合接口优先覆盖全部模型的 Pi，切换 Harness 时说明可用范围，编辑时区分模型接口", async () => {
  const user = userEvent.setup();
  const group: AgentProviderGroup = {
    ...alternative, provider_id: "custom-37", provider_name: "Relay", credential_type: "custom", credential_id: 37,
    models: [
      { ...alternative.models[0], engine_options: [
        { engine_kind: "claude_code", wire_protocol: "anthropic" },
        { engine_kind: "pi", wire_protocol: "anthropic" },
      ] },
      { model_id: "gpt", display_name: "GPT", default_engine_kind: "codex", default_wire_protocol: "openai_responses",
        engine_options: [
          { engine_kind: "codex", wire_protocol: "openai_responses" },
          { engine_kind: "pi", wire_protocol: "openai_responses" },
        ] },
    ],
  };
  const agent: Agent = { ...first, wire_protocol: "anthropic", eligible_models: ["claude"] };
  const pending = createDeferred<Agent>();
  const update = vi.spyOn(API, "updateAgent").mockReturnValue(pending.promise);
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [] });
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue(defaults);
  vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ agents: [agent], provider_groups: [group] });
  vi.spyOn(useConfigStatusStore.getState(), "refresh").mockResolvedValue();
  const save = vi.spyOn(API, "createAgent").mockResolvedValue(agent);
  render(<CredentialsSection />);
  await user.click(await screen.findByRole("button", { name: "添加 Agent" }));
  const radios = within(screen.getByRole("radiogroup", { name: "Harness" }));
  const pi = radios.getByRole("radio", { name: /Pi.*全部 2 个模型.*Anthropic · OpenAI Responses/, checked: true });
  expect(radios.getAllByRole("radio")[0]).toBe(pi);
  expect(screen.queryByRole("note")).not.toBeInTheDocument();
  await user.click(radios.getByRole("radio", { name: /Claude Code.*1 \/ 2 个模型.*Anthropic/ }));
  expect(screen.getByRole("note")).toHaveTextContent(/1 \/ 2.*Pi/);
  await user.click(radios.getByRole("radio", { name: /Codex.*1 \/ 2 个模型.*OpenAI Responses/ }));
  expect(screen.getByRole("note")).toHaveTextContent(/1 \/ 2.*Pi/);
  await user.click(pi);
  expect(screen.queryByRole("note")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "添加" }));
  expect(save).toHaveBeenCalledWith(expect.objectContaining({ engine_kind: "pi", provider_id: "custom-37" }));
  await user.click(await screen.findByRole("button", { name: /更多操作/ }));
  await user.click(await screen.findByRole("menuitem", { name: "编辑" }));
  expect(screen.getByRole("radio", { name: /Claude Code/, checked: true })).toBeVisible();
  await user.click(screen.getByRole("radio", { name: /Pi/ }));
  await user.click(screen.getByText("限制可用模型"));
  expect(screen.getByRole("button", { name: /Claude.*Anthropic/ })).toBeVisible();
  expect(screen.getByRole("button", { name: /GPT.*OpenAI Responses/ })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "保存" }));
  expect(update).toHaveBeenCalledWith(agent.id, { engine_kind: "pi", wire_protocol: null });
  expect(screen.getByLabelText("显示名")).toBeDisabled();
  expect(screen.getByRole("button", { name: "全部模型" })).toBeDisabled();
  expect(screen.getByRole("button", { name: /GPT.*OpenAI Responses/ })).toBeDisabled();
  await act(async () => pending.resolve(agent));
});

it("原模型已停用时仍可仅改名，保留模型和协议", async () => {
  const user = userEvent.setup();
  const agent: Agent = { ...first, provider_id: "anthropic", models: ["paused"],
    eligible_models: [], wire_protocol: "anthropic", health_status: "no_eligible_models" };
  vi.spyOn(useConfigStatusStore.getState(), "refresh").mockResolvedValue();
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue(defaults);
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [] });
  vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ agents: [agent], provider_groups: [alternative] });
  const update = vi.spyOn(API, "updateAgent").mockResolvedValue(agent);
  render(<CredentialsSection />);
  await user.click(await screen.findByRole("button", { name: /更多操作/ }));
  await user.click(await screen.findByRole("menuitem", { name: "编辑" }));
  await user.type(screen.getByLabelText("显示名"), " 2");
  await user.click(screen.getByRole("button", { name: "保存" }));
  expect(update).toHaveBeenCalledWith(11, { display_name: "#37 Twin 2" });
});

it("缺少密钥时保留原供应商与协议，仅显式切换供应商才清除协议", async () => {
  const user = userEvent.setup();
  const agent: Agent = {
    id: 23, display_name: "Review", source_kind: "provider", provider_id: "openai", provider_display_name: "OpenAI",
    engine_kind: "codex", wire_protocol: "openai_responses", billing_mode: "metered",
    models: ["gpt-5"], eligible_models: [], health_status: "credential_missing",
    preset_id: null, account_ref: null, account_label: null, plan_tier: null, cli_path: null,
    state_dir: null, created_at: null, is_default: false,
  };
  vi.spyOn(useConfigStatusStore.getState(), "refresh").mockResolvedValue();
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue({
    agent_id: null, model: null, permission_mode: "auto", reasoning_effort: null,
    reasoning_efforts_known: false, allowed_reasoning_efforts: [], hide_reasoning_effort: true,
  });
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [] });
  vi.spyOn(API, "getAgentModelOptions")
    .mockResolvedValueOnce({ agents: [
      agent,
      { ...agent, id: 24, display_name: "Agent 24", provider_id: "custom-8", health_status: "no_eligible_models" },
      { ...agent, id: 25, display_name: "Agent 25", health_status: "provider_deleted" },
      { ...agent, id: 26, display_name: "Agent 26", health_status: "engine_unavailable" },
    ], provider_groups: [alternative] })
    .mockResolvedValue({ agents: [{ ...agent, is_default: true }], provider_groups: [alternative] });
  const update = vi.spyOn(API, "updateAgent").mockResolvedValue(agent);
  render(<CredentialsSection />);
  expect(await screen.findByRole("link", { name: "去启用模型" })).toHaveAttribute("href", "/app/settings?section=providers&custom=8");
  expect(screen.getByRole("link", { name: "去供应商设置" })).toHaveAttribute("href", "/app/settings?section=providers&cap=text");
  expect(screen.getByRole("link", { name: "去安装 Harness" })).toHaveAttribute("href", "/app/settings?section=agent-harness");
  expect(screen.queryByRole("button", { name: "发送测试消息" })).not.toBeInTheDocument();
  const card = await screen.findByRole("article", { name: "Review" });
  expect(within(card).getByRole("link", { name: "去补密钥" })).toHaveAttribute("href", "/app/settings?section=providers&provider=openai");
  expect(within(card).getByText("缺少密钥")).toBeVisible();
  expect(screen.getByRole("heading", { name: "我的 Agent · 4" })).toBeVisible();
  await user.click(within(card).getByRole("button", { name: /更多操作/ }));
  expect(await screen.findByRole("menuitem", { name: "编辑" })).toBeVisible();
  expect(screen.queryByRole("menuitem", { name: "复制 Agent" })).not.toBeInTheDocument();
  expect(screen.getByRole("menuitem", { name: "删除" })).toBeVisible();
  expect(screen.queryByRole("menuitem", { name: "发送测试消息" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("menuitem", { name: "编辑" }));
  expect(screen.getByRole("combobox", { name: "供应商" })).toHaveTextContent("OpenAI");
  await user.type(screen.getByLabelText("显示名"), " 2");
  await user.click(screen.getByRole("button", { name: "保存" }));
  expect(update).toHaveBeenCalledWith(23, { display_name: "Review 2" });

  expect(await screen.findByRole("link", { name: "去补密钥" })).toBeVisible();
  expect(screen.queryByText("默认")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /更多操作/ }));
  await user.click(await screen.findByRole("menuitem", { name: "编辑" }));
  await user.click(screen.getByRole("combobox", { name: "供应商" }));
  await user.click(await screen.findByRole("option", { name: "Anthropic" }));
  await user.click(screen.getByRole("button", { name: "保存" }));
  expect(update).toHaveBeenLastCalledWith(23, expect.objectContaining({ provider_id: "anthropic", wire_protocol: null }));
});

it("首次配置时可直达文本供应商或打开订阅登录，已有供应商可直接创建 Agent", async () => {
  const user = userEvent.setup();
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [] });
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue({
    agent_id: null, model: null, permission_mode: "auto", reasoning_effort: null,
    reasoning_efforts_known: false, allowed_reasoning_efforts: [], hide_reasoning_effort: true,
  });
  const options = vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ agents: [], provider_groups: [] });
  const previous = useConfigStatusStore.getState();
  useConfigStatusStore.setState({ initialized: true, isEmbeddedAgentConfigured: false });
  const page = render(<CredentialsSection />);
  expect(await screen.findByRole("link", { name: "配置供应商" })).toHaveAttribute("href", "/app/settings?section=providers&cap=text");
  expect(screen.queryByRole("heading", { name: "新会话" })).not.toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "添加你的第一个 Agent" })).toBeVisible();
  expect(screen.getByText("接入后即可在项目里协助写脚本、做分镜与剪辑。")).toBeVisible();
  expect(screen.getByRole("heading", { name: "使用 API 密钥" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "登录订阅账号或本地工具" })).toBeVisible();
  expect(screen.queryByRole("note")).not.toBeInTheDocument();
  for (const name of ["Claude Code", "Codex", "Antigravity", "Pi"]) {
    expect(within(screen.getByRole("img", { name })).getByTestId("lobehub-stub-icon")).toBeVisible();
  }
  await user.click(screen.getByRole("button", { name: "直接接入" }));
  expect(screen.getByRole("button", { name: "订阅账号", pressed: true })).toBeVisible();
  page.unmount();
  useConfigStatusStore.setState(previous);

  options.mockResolvedValue({ agents: [], provider_groups: [alternative] });
  render(<CredentialsSection />);
  await user.click(await screen.findByRole("button", { name: "添加供应商 Agent" }));
  expect(screen.getByRole("combobox", { name: "供应商" })).toHaveTextContent("Anthropic");
});

it("直连 Agent 可在卡片测试连接，从新会话选择 CLI 默认模型", async () => {
  const user = userEvent.setup();
  const local: Agent = {
    id: 42, display_name: "Local", source_kind: "local_acp", engine_kind: "acp", preset_id: "antigravity",
    eligible_models: [], cli_path: "agy", cli_args: ["acp", "--stdio"], provider_id: null, wire_protocol: null,
    billing_mode: "subscription", health_status: "ready", account_ref: null, account_label: null, plan_tier: null,
    state_dir: null, created_at: null, is_default: false,
  };
  vi.spyOn(useConfigStatusStore.getState(), "refresh").mockResolvedValue();
  const localDefaults: AgentSessionDefaultsResponse = {
    agent_id: 42, model: null, permission_mode: "auto", reasoning_effort: null,
    reasoning_efforts_known: true, allowed_reasoning_efforts: [], hide_reasoning_effort: true,
  };
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValueOnce(defaults).mockResolvedValue(localDefaults);
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [] });
  vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ agents: [first, local], provider_groups: [] });
  const promote = vi.spyOn(API, "setDefaultAgent").mockResolvedValue({ agent_id: 42 });
  const patch = vi.spyOn(API, "updateAgentSessionDefaults").mockResolvedValue(localDefaults);
  const test = vi.spyOn(API, "streamTestAgent").mockImplementation(async (_, { onDone }) => {
    onDone({ overall: "fail", reply: "", error: "Handshake rejected", diagnosis: "acp_handshake_failed", latency_ms: 10 });
  });
  render(<CredentialsSection />);
  const card = within(await screen.findByRole("article", { name: "Local" }));
  expect(card.getByText("agy acp --stdio")).toBeVisible();
  await user.click(card.getByRole("button", { name: "发送测试消息" }));
  expect(test).toHaveBeenCalledWith(42, expect.anything());
  expect(await card.findByRole("status")).toHaveTextContent("本地 ACP 会话握手失败");
  expect(card.getByRole("status")).toHaveTextContent("Handshake rejected");
  await user.click(card.getByRole("button", { name: /更多操作/ }));
  await user.click(await screen.findByRole("menuitem", { name: "设为默认" }));
  expect(promote).toHaveBeenCalledWith(42);
  expect(await card.findByText("默认")).toBeVisible();
  expect(screen.queryByRole("button", { name: /推理强度/ })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /默认模型.*Local/ }));
  expect(screen.queryByTestId("agent-trigger-effort")).not.toBeInTheDocument();
  expect(screen.queryByTestId("agent-effort-panel")).not.toBeInTheDocument();
  await user.click(await screen.findByRole("button", { name: "CLI 默认" }));
  expect(patch).toHaveBeenCalledWith({ agent_id: 42, model: null });
});

it("新会话只保存改动项，切换模型后按新 Agent 的能力和默认值刷新卡片", async () => {
  const user = userEvent.setup();
  const other: Agent = { ...second, models: null, eligible_models: ["model-y", "opus"] };
  const broken: Agent = { ...first, id: 3, display_name: "Offline", is_default: false, health_status: "credential_missing" };
  const high = { ...defaults, reasoning_effort: "high" as const };
  const next = {
    ...defaults, agent_id: 12, provider_id: "custom-8", engine_kind: "pi", wire_protocol: "openai_chat" as const,
    model: "opus", hide_reasoning_effort: true, allowed_reasoning_efforts: [],
  };
  vi.spyOn(useConfigStatusStore.getState(), "refresh").mockResolvedValue();
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [] });
  vi.spyOn(API, "getAgentModelOptions")
    .mockResolvedValue({ agents: [first, other, broken], provider_groups: [] });
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue(defaults);
  let finishPermission!: (value: AgentSessionDefaultsResponse) => void;
  const pendingPermission = new Promise<AgentSessionDefaultsResponse>(resolve => { finishPermission = resolve; });
  const patch = vi.spyOn(API, "updateAgentSessionDefaults").mockResolvedValueOnce(high).mockResolvedValueOnce(next)
    .mockReturnValue(pendingPermission);
  render(<CredentialsSection />);
  await user.click(await screen.findByRole("button", { name: /默认模型.*model-x/ }));
  expect(screen.queryByRole("radio", { name: "中" })).not.toBeInTheDocument();
  await user.click(await screen.findByRole("radio", { name: "高" }));
  expect(patch).toHaveBeenLastCalledWith({ reasoning_effort: "high" });
  expect(await screen.findByRole("button", { name: /默认模型.*model-x · 高/ })).toBeVisible();
  expect(screen.getByRole("article", { name: "#37 Twin" })).not.toHaveTextContent("推理");
  await user.click(screen.getByRole("button", { name: /默认模型.*#37 Twin · model-x/ }));
  const picker = within(await screen.findByRole("dialog", { name: "默认模型" }));
  expect(picker.queryByText("Offline")).not.toBeInTheDocument();
  expect(picker.queryByRole("link", { name: "管理 Agent" })).not.toBeInTheDocument();
  expect(picker.queryByTestId("agent-switch-cache-warning")).not.toBeInTheDocument();
  await user.click(picker.getByRole("tab", { name: "#8 Twin" }));
  await user.click(picker.getByRole("button", { name: "opus" }));
  expect(patch).toHaveBeenLastCalledWith({ agent_id: 12, model: "opus" });
  expect(await screen.findByRole("button", { name: /默认模型.*#8 Twin · opus/ })).toBeVisible();
  expect(screen.queryByRole("button", { name: /推理强度/ })).not.toBeInTheDocument();
  expect(screen.getByRole("article", { name: "#8 Twin" })).toHaveTextContent("默认");
  expect(screen.getByRole("article", { name: "#8 Twin" })).not.toHaveTextContent("opus");
  expect(screen.getByRole("article", { name: "#37 Twin" })).not.toHaveTextContent("默认");
  const permissions = within(screen.getByRole("group", { name: "权限" }));
  await user.click(permissions.getByRole("button", { name: "每次审批" }));
  expect(patch).toHaveBeenLastCalledWith({ permission_mode: "approval-required" });
  expect(permissions.getByRole("button", { name: "每次审批" })).toBeDisabled();
  expect(screen.getByRole("button", { name: /默认模型.*#8 Twin · opus/ })).toBeEnabled();
  await act(async () => finishPermission({ ...next, permission_mode: "approval-required" }));
  expect(permissions.getByRole("button", { name: "每次审批", pressed: true })).toBeVisible();
});

it("订阅 Agent 停止后忽略迟到的回复，卸载卡片时取消重试", async () => {
  const user = userEvent.setup();
  const oauth: Agent = { ...first, source_kind: "oauth", provider_id: null, billing_mode: "subscription" };
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue(defaults);
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [] });
  vi.spyOn(useConfigStatusStore.getState(), "refresh").mockResolvedValue();
  vi.spyOn(API, "getAgentModelOptions")
    .mockResolvedValueOnce({ agents: [oauth], provider_groups: [] })
    .mockResolvedValue({ agents: [{ ...oauth, health_status: "engine_unavailable" }, second], provider_groups: [] });
  vi.spyOn(API, "updateAgentSessionDefaults").mockResolvedValue({
    ...defaults, agent_id: second.id, model: second.eligible_models[0], permission_mode: "approval-required",
  });
  const send = vi.spyOn(API, "streamTestAgent").mockImplementation((_, { signal }) =>
    new Promise<void>((resolve) => signal.addEventListener("abort", () => resolve())));
  const page = render(<CredentialsSection />);
  await user.click(await screen.findByRole("button", { name: "发送测试消息" }));
  const previous = send.mock.calls[0][1];
  await user.click(screen.getByRole("button", { name: "停止" }));
  expect(previous.signal.aborted).toBe(true);
  await user.click(screen.getByRole("button", { name: "发送测试消息" }));
  act(() => previous.onDelta("stale"));
  expect(screen.queryByText("stale")).not.toBeInTheDocument();
  const current = send.mock.calls[1][1].signal;
  expect(current.aborted).toBe(false);
  await user.click(screen.getByRole("button", { name: "每次审批" }));
  expect(await screen.findByRole("button", { name: /默认模型.*#8 Twin/ })).toBeVisible();
  expect(within(screen.getByRole("article", { name: oauth.display_name })).getByRole("button", { name: "停止" })).toBeVisible();
  page.unmount();
  expect(current.aborted).toBe(true);
});

it("订阅账号显示身份，新会话按 CLI 默认、目录名称和自定义 ID 排列", async () => {
  const user = userEvent.setup();
  const agent: Agent = {
    ...first, display_name: "Studio", source_kind: "oauth", provider_id: null, billing_mode: "subscription",
    account_label: "artist@example.com", plan_tier: "Max", eligible_models: ["sonnet", "custom"],
  };
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [] });
  const options = vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({
    agents: [agent], provider_groups: [], direct_model_labels: { sonnet: "Claude Sonnet 5.5" },
    direct_model_efforts: { custom: ["max"] }, favorites: ["agent:11"],
  });
  const star = vi.spyOn(API, "updateAgentModelFavorites").mockImplementation(async favorites => ({ favorites }));
  vi.spyOn(useConfigStatusStore.getState(), "refresh").mockResolvedValue();
  const patch = vi.spyOn(API, "updateAgentSessionDefaults").mockResolvedValue({
    ...defaults, provider_id: null, model: "custom", reasoning_effort: "max", allowed_reasoning_efforts: ["max"],
  });
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue({ ...defaults, provider_id: null, model: "sonnet" });
  render(<CredentialsSection />);
  const card = within(await screen.findByRole("article", { name: "Studio" }));
  expect(card.getByText("artist@example.com · Max")).toBeVisible();
  expect(card.getByText("Claude Code · 订阅账号")).toBeVisible();
  await user.click(screen.getByRole("button", { name: /默认模型.*Studio · Claude Sonnet 5.5/ }));
  const picker = within(await screen.findByRole("dialog", { name: "默认模型" }));
  expect(picker.getAllByRole("listitem").map(item => item.textContent)).toEqual(["CLI 默认", "Claude Sonnet 5.5", "custom"]);
  await user.type(picker.getByRole("searchbox", { name: "搜索模型" }), "cus");
  expect(picker.getAllByRole("listitem")).toHaveLength(1);
  await user.click(picker.getByRole("button", { name: "收藏 custom" }));
  expect(star).toHaveBeenCalledWith(["agent:11", "agent:11:custom"]);
  await user.click(picker.getByRole("tab", { name: "收藏" }));
  expect(picker.getAllByRole("listitem")).toHaveLength(2);
  expect(options).toHaveBeenCalledTimes(1);
  await user.hover(picker.getByRole("button", { name: /^custom.*Studio/ }));
  expect(picker.getAllByRole("radio")).toHaveLength(1);
  await user.click(picker.getByRole("radio", { name: "最高" }));
  expect(patch).toHaveBeenCalledWith({ agent_id: 11, model: "custom", reasoning_effort: "max" });
  expect(await screen.findByRole("button", { name: /默认模型.*Studio · custom · 最高/ })).toBeVisible();
});

it("未限制模型的供应商默认收起限制选项，只有一个供应商和 Harness 时隐藏选择器", async () => {
  const user = userEvent.setup();
  const agent = { ...first, provider_id: "anthropic", eligible_models: ["claude"] };
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [] });
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue(defaults);
  vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ agents: [agent], provider_groups: [alternative] });
  render(<CredentialsSection />);
  await user.click(await screen.findByRole("button", { name: /更多操作/ }));
  await user.click(await screen.findByRole("menuitem", { name: "编辑" }));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.queryByRole("combobox")).not.toBeInTheDocument();
  expect(dialog.getByText("全部模型")).not.toBeVisible();
  await user.click(dialog.getByText("限制可用模型"));
  expect(dialog.getByRole("button", { name: "全部模型", pressed: true })).toBeVisible();
});

it("默认模型重载晚于收藏保存返回时保留新收藏", async () => {
  const user = userEvent.setup();
  let resolveStar!: (value: { favorites: string[] }) => void;
  let resolveReload!: (value: Awaited<ReturnType<typeof API.getAgentModelOptions>>) => void;
  const baseOptions: Awaited<ReturnType<typeof API.getAgentModelOptions>> = {
    agents: [first, second],
    provider_groups: [alternative],
    favorites: [],
  };
  vi.spyOn(useConfigStatusStore.getState(), "refresh").mockResolvedValue();
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [] });
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue(defaults);
  vi.spyOn(API, "getAgentModelOptions")
    .mockResolvedValueOnce(baseOptions)
    .mockImplementationOnce(() => new Promise(resolve => { resolveReload = resolve; }));
  vi.spyOn(API, "updateAgentModelFavorites").mockImplementation(() => new Promise(resolve => { resolveStar = resolve; }));
  vi.spyOn(API, "updateAgentSessionDefaults").mockResolvedValue({ ...defaults, agent_id: 12, model: "model-y", engine_kind: "pi" });
  render(<CredentialsSection />);
  await user.click(await screen.findByRole("button", { name: /默认模型.*#37 Twin/ }));
  const picker = within(await screen.findByRole("dialog", { name: "默认模型" }));
  await user.click(picker.getByRole("button", { name: "收藏 model-x" }));
  await user.click(picker.getByRole("tab", { name: "#8 Twin" }));
  await user.click(picker.getByRole("button", { name: /^model-y/ }));
  await act(async () => {
    resolveStar({ favorites: ["agent:11:model-x"] });
    resolveReload({ ...baseOptions, favorites: [] });
  });
  await user.click(await screen.findByRole("button", { name: /默认模型.*#8 Twin/ }));
  const reopened = within(await screen.findByRole("dialog", { name: "默认模型" }));
  await user.click(reopened.getByRole("tab", { name: "收藏" }));
  expect(reopened.getAllByRole("listitem")).toHaveLength(1);
});

it("只提示已使用的 Harness 更新并链接到维护页", async () => {
  const status = {
    installed: true, version: "1.0", latest_version: "2.0", update_status: "update_available" as const,
    resolved_path: null, real_path: null, resolved_source: "managed" as const, explicit_path: null, manual_install_hint: "",
  };
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [
    { ...status, engine_kind: "claude_code", display_name: "Claude Code", in_use: true },
    { ...status, engine_kind: "pi", display_name: "Pi", in_use: false },
  ] });
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue(defaults);
  vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ agents: [first], provider_groups: [] });
  render(<CredentialsSection />);
  expect(await screen.findByText("Claude Code 有新版本可用")).toBeVisible();
  expect(screen.getByRole("link", { name: "前往更新 →" })).toHaveAttribute("href", "/app/settings?section=agent-harness");
});
