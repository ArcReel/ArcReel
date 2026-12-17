import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { API } from "@/api";
import { ProviderSection } from "@/components/studio/system-settings/ProviderSection";
import { useConfigStatusStore } from "@/stores/config-status-store";
import type { AgentSessionDefaultsResponse } from "@/types";
import type { Agent, AgentProviderGroup } from "@/types/agent/agent-connection";
import { CredentialsSection } from "./CredentialsSection";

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
  const defaults: AgentSessionDefaultsResponse = {
    agent_id: 11, provider_id: "custom-37", model: "model-x", engine_kind: "claude_code", wire_protocol: "anthropic",
    permission_mode: "auto", reasoning_effort: null, reasoning_efforts_known: false, allowed_reasoning_efforts: [], hide_reasoning_effort: false,
  };
  const first: Agent = {
    id: 11, display_name: "#37 Twin", source_kind: "provider", provider_id: "custom-37", engine_kind: "claude_code",
    wire_protocol: null, billing_mode: "metered", model: "model-x", models: null, eligible_models: ["model-x"],
    health_status: "ready", reasoning_effort: null, preset_id: null, account_ref: null, account_label: null,
    plan_tier: null, cli_path: null, state_dir: null, created_at: null, is_default: true,
  };
  const second: Agent = { ...first, wire_protocol: "openai_chat", id: 12, display_name: "#8 Twin", provider_id: "custom-8", is_default: false, reasoning_effort: "high",
    model: "model-y", engine_kind: "pi", models: ["model-y"], eligible_models: ["model-y"] };
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [] });
  vi.spyOn(API, "getAgentModelOptions").mockResolvedValueOnce({ agents: [first], provider_groups: groups }).mockResolvedValue({ agents: [second, first], provider_groups: groups });
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue(defaults);
  const save = vi.spyOn(API, "createAgent").mockResolvedValue(second);

  render(<CredentialsSection />);
  expect(within(await screen.findByRole("article", { name: "#37 Twin" })).getByText("默认 Agent")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "添加 Agent" }));
  expect(screen.queryByRole("heading", { name: "新会话默认权限" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "供应商模型", pressed: true })).toHaveTextContent("3 个供应商 · 4 个模型");
  const choice = screen.getByRole("combobox", { name: "供应商" });
  await user.click(choice);
  await user.click(await screen.findByRole("option", { name: "#8 Twin" }));
  expect(choice).toHaveTextContent("#8 Twin");
  await user.click(screen.getByRole("combobox", { name: "Harness" }));
  await user.click(await screen.findByRole("option", { name: "Pi" }));
  await user.click(screen.getByRole("button", { name: "Model Y" }));
  await user.click(screen.getByRole("combobox", { name: "默认模型" }));
  await user.click(await screen.findByRole("option", { name: "Model Y" }));
  await user.click(screen.getByRole("button", { name: "添加" }));
  expect(save).toHaveBeenCalledWith(expect.objectContaining({ provider_id: "custom-8", model: "model-y", engine_kind: "pi", models: ["model-y"], source_kind: "provider" }));
  expect(await screen.findByRole("heading", { name: "#8 Twin" })).toBeVisible();
  expect(screen.queryByText("#37 Twin · model-x")).not.toBeInTheDocument();
  expect(screen.queryByRole("group", { name: "推理强度" })).not.toBeInTheDocument();
  const permissions = within(screen.getByRole("group", { name: "新会话默认权限" }));
  const patch = vi.spyOn(API, "updateAgentSessionDefaults")
    .mockResolvedValue({ ...defaults, permission_mode: "approval-required" });
  await user.click(permissions.getByRole("button", { name: "每次审批" }));
  expect(patch).toHaveBeenCalledWith({ permission_mode: "approval-required" });
  expect(permissions.getByRole("button", { name: "每次审批", pressed: true })).toBeVisible();
  const selected = screen.getByRole("article", { name: "#8 Twin" });
  const firstRow = screen.getByRole("article", { name: "#37 Twin" });
  expect(selected).toHaveTextContent("推理 高");
  expect(firstRow).not.toHaveTextContent("推理");
  expect(firstRow).toHaveTextContent("Model X · 1 个模型 · Claude Code");
  expect(within(firstRow).getByRole("button", { name: "发送测试消息" })).toBeVisible();
  expect(firstRow.compareDocumentPosition(selected)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  expect(screen.getByRole("heading", { name: "其他 Agent · 1" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "新会话默认权限" }).compareDocumentPosition(firstRow))
    .toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  const send = vi.spyOn(API, "testTextModel").mockResolvedValue({ success: true, message: "Model Y OK" });
  await user.click(within(selected).getByRole("button", { name: /更多操作/ }));
  await user.click(await screen.findByRole("menuitem", { name: "发送测试消息" }));
  expect(send).not.toHaveBeenCalled();
  await user.click(await screen.findByRole("button", { name: "开始测试" }));
  expect(send).toHaveBeenCalledWith({ backend: "custom-8/model-y" });
  expect(await within(selected).findByRole("status")).toHaveTextContent("Model Y OK");
  await user.click(within(selected).getByRole("button", { name: /更多操作/ }));
  await user.click(await screen.findByRole("menuitem", { name: "编辑" }));
  expect(screen.getByRole("link", { name: "管理接入方案" })).toHaveAttribute("href", expect.stringContaining("custom=8"));
  const update = vi.spyOn(API, "updateAgent").mockResolvedValue(second);
  await user.type(screen.getByLabelText("显示名"), " 2");
  await user.click(screen.getByRole("button", { name: "保存" }));
  expect(update).toHaveBeenCalledWith(12, expect.objectContaining({ provider_id: "custom-8", wire_protocol: "openai_chat" }));
});

const alternative: AgentProviderGroup = {
  vendor_id: "anthropic", vendor_name: "Anthropic", provider_id: "anthropic", provider_name: "Anthropic",
  credential_type: "builtin", credential_id: 2, plan_label: null, credential_label: null, billing_mode: "metered",
  models: [{
    model_id: "claude", display_name: "Claude", default_engine_kind: "claude_code", default_wire_protocol: "anthropic",
    engine_options: [{ engine_kind: "claude_code", wire_protocol: "anthropic" }],
  }],
};

it("缺少密钥时保留原供应商与协议，仅显式切换供应商才清除协议", async () => {
  const user = userEvent.setup();
  const agent: Agent = {
    id: 23, display_name: "Review", source_kind: "provider", provider_id: "openai", provider_display_name: "OpenAI",
    engine_kind: "codex", wire_protocol: "openai_responses", billing_mode: "metered", model: "gpt-5",
    models: ["gpt-5"], eligible_models: [], health_status: "credential_missing", reasoning_effort: null,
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
  expect(screen.queryByRole("button", { name: "测试连接" })).not.toBeInTheDocument();
  const card = await screen.findByRole("article", { name: "Review" });
  expect(within(card).getByRole("link", { name: "去补密钥" })).toHaveAttribute("href", "/app/settings?section=providers&provider=openai");
  expect(within(card).getByText("缺少密钥")).toBeVisible();
  expect(screen.getByRole("heading", { name: "其他 Agent · 4" })).toBeVisible();
  await user.click(within(card).getByRole("button", { name: /更多操作/ }));
  expect(await screen.findByRole("menuitem", { name: "复制 Agent" })).toBeVisible();
  expect(screen.getByRole("menuitem", { name: "删除" })).toBeVisible();
  expect(screen.queryByRole("menuitem", { name: "发送测试消息" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("menuitem", { name: "编辑" }));
  expect(screen.getByRole("combobox", { name: "供应商" })).toHaveTextContent("OpenAI");
  await user.type(screen.getByLabelText("显示名"), " 2");
  await user.click(screen.getByRole("button", { name: "保存" }));
  expect(update).toHaveBeenCalledWith(23, { display_name: "Review 2" });

  expect(await screen.findByText("默认 Agent")).toBeVisible();
  expect(screen.getByRole("link", { name: "去补密钥" })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "编辑" }));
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
  expect(await screen.findByRole("link", { name: "接入 API 供应商" })).toHaveAttribute("href", "/app/settings?section=providers&cap=text");
  expect(screen.queryByRole("heading", { name: "新会话默认权限" })).not.toBeInTheDocument();
  expect(screen.queryByRole("note")).not.toBeInTheDocument();
  for (const name of ["Claude Code", "Codex", "Antigravity", "Pi"]) {
    expect(within(screen.getByRole("img", { name })).getByTestId("lobehub-stub-icon")).toBeVisible();
  }
  await user.click(screen.getByRole("button", { name: "连接订阅或本地 Agent" }));
  expect(screen.getByRole("button", { name: "订阅账号（OAuth）", pressed: true })).toBeVisible();
  page.unmount();
  useConfigStatusStore.setState(previous);

  options.mockResolvedValue({ agents: [], provider_groups: [alternative] });
  render(<CredentialsSection />);
  await user.click(await screen.findByRole("button", { name: "接入 API 供应商" }));
  expect(screen.getByRole("combobox", { name: "供应商" })).toHaveTextContent("Anthropic");
});

it("直连 Agent 从菜单测试连接，结果留在原卡片，切换默认后可直接测试", async () => {
  const user = userEvent.setup();
  const local: Agent = {
    id: 42, display_name: "Local", source_kind: "local_acp", engine_kind: "acp", preset_id: "antigravity",
    model: null, eligible_models: [], reasoning_effort: null, cli_path: "agy", provider_id: null, wire_protocol: null,
    billing_mode: "subscription", health_status: "ready", account_ref: null, account_label: null, plan_tier: null,
    state_dir: null, created_at: null, is_default: false,
  };
  vi.spyOn(useConfigStatusStore.getState(), "refresh").mockResolvedValue();
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue({
    agent_id: null, model: null, permission_mode: "auto", reasoning_effort: null,
    reasoning_efforts_known: false, allowed_reasoning_efforts: [], hide_reasoning_effort: true,
  });
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [] });
  vi.spyOn(API, "getAgentModelOptions")
    .mockResolvedValueOnce({ agents: [local], provider_groups: [] })
    .mockResolvedValue({ agents: [{ ...local, is_default: true }], provider_groups: [] });
  const promote = vi.spyOn(API, "setDefaultAgent").mockResolvedValue({ agent_id: 42 });
  const test = vi.spyOn(API, "testAgent").mockResolvedValue({
    overall: "ok", messages_url: "local", diagnosis: null, suggestion: null,
    messages_probe: { success: true, status_code: 200, latency_ms: 12, error: null },
  });
  render(<CredentialsSection />);
  const card = within(await screen.findByRole("article", { name: "Local" }));
  await user.click(card.getByRole("button", { name: /更多操作/ }));
  await user.click(await screen.findByRole("menuitem", { name: "测试连接" }));
  expect(test).toHaveBeenCalledWith(42);
  expect(await card.findByRole("status")).toHaveTextContent("连通正常");
  await user.click(card.getByRole("button", { name: "设为默认" }));
  expect(promote).toHaveBeenCalledWith(42);
  expect(await screen.findByRole("button", { name: "测试连接" })).toBeVisible();
});
