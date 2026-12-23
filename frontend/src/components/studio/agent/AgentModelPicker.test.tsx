import userEvent from "@testing-library/user-event";
import { createRef } from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { API } from "@/api";
import type { AgentSessionConfig } from "@/types";
import AgentModelPicker from "./AgentModelPicker";

function renderModels(source: "oauth" | "provider") {
  const config: AgentSessionConfig = {
    source_kind: "direct", engine_kind: "claude_code", agent_id: 7, model: "opus",
    reasoning_effort: null, permission_mode: "auto", connection_missing: false, account_changed: false,
    archived_readonly: false, capabilities: null, reasoning_efforts_known: false,
    allowed_reasoning_efforts: [], hide_reasoning_effort: false,
  };
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue(config);
  vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({
    direct_model_labels: { sonnet: "Claude Sonnet 5.5" },
    direct_model_efforts: source === "oauth" ? { sonnet: ["low", "high", "max"] } : {},
    favorites: ["agent:7"],
    agents: [{
      id: 7, account_ref: null, state_dir: null, created_at: null, provider_id: source === "provider" ? "anthropic" : null, wire_protocol: null,
      health_status: "ready", eligible_models: ["sonnet", "opus"], display_name: "Claude", source_kind: source, engine_kind: "claude_code",
      billing_mode: "subscription", preset_id: null, account_label: null, plan_tier: null,
      models: ["sonnet", "opus"], cli_path: null, is_default: true,
    }, {
      id: 8, account_ref: null, state_dir: null, created_at: null, provider_id: null, wire_protocol: null,
      health_status: "ready", eligible_models: ["gpt"], display_name: "Codex", source_kind: "oauth", engine_kind: "codex",
      billing_mode: "subscription", preset_id: null, account_label: null, plan_tier: null, cli_path: null, is_default: false,
    }],
    provider_groups: source === "provider" ? [{
      vendor_id: "vendor", vendor_name: "vendor", provider_id: "anthropic", provider_name: "Anthropic",
      credential_id: 1, credential_type: "builtin", credential_label: null, plan_label: null, billing_mode: "metered",
      models: ["sonnet", "opus"].map(model_id => ({
        model_id, display_name: "Same name", default_engine_kind: "claude_code", default_wire_protocol: "anthropic", engine_options: [],
      })),
    }] : [],
  });
  const star = vi.spyOn(API, "updateAgentModelFavorites").mockImplementation(async (favorites) => ({ favorites }));
  const onSwitchConfig = vi.fn().mockResolvedValue(true);
  const anchor = createRef<HTMLDivElement>();
  const openChange = vi.fn();
  render(
    <div ref={anchor}>
      <AgentModelPicker
        anchor={anchor} sessionConfig={config} hasExistingSession disabled={false} switching={false}
        pickerOpen onPickerOpenChange={openChange} onSwitchConfig={onSwitchConfig}
      />
    </div>,
  );
  return { star, openChange, onSwitchConfig };
}

it.each(["oauth", "provider"] as const)("%s 的旧收藏指向默认模型，支持切换和收藏其他模型", async (source) => {
  const { star, openChange, onSwitchConfig } = renderModels(source);
  const key = source === "oauth" ? "agent:7" : "agent:7:sonnet";
  const favorite = await screen.findByTestId(`agent-option-${key}`);
  expect(favorite).toHaveTextContent(source === "oauth" ? "CLI 默认" : "Same namesonnet");
  expect(favorite.closest("li")?.previousElementSibling).toBeNull();
  expect(screen.getByTestId("agent-option-agent:7:sonnet")).toHaveTextContent(
    source === "oauth" ? "Claude Sonnet 5.5" : "Same namesonnet",
  );
  expect(within(favorite.closest("li")!).getByRole("button", { pressed: true })).toBeVisible();
  expect(screen.getByRole("tab", { name: "Claude" })).toHaveAttribute("aria-selected", "true");
  const opus = screen.getByTestId("agent-option-agent:7:opus");
  expect(opus).toHaveTextContent(source === "provider" ? "Same nameopus" : "opus");
  expect(opus).toHaveAttribute("aria-current", "true");
  fireEvent.click(within(opus.closest("li")!).getByRole("button", { pressed: false }));
  expect(star).toHaveBeenCalledWith([key, "agent:7:opus"]);
  const manage = screen.getByRole("link", { name: "管理 Agent" });
  expect(manage).toHaveAttribute("href", "/app/settings?section=arcreel-agent");
  fireEvent.click(manage);
  expect(openChange).toHaveBeenCalledWith(false);
  openChange.mockClear();
  fireEvent.click(screen.getByTestId("agent-option-agent:7:sonnet"));
  expect(openChange).toHaveBeenCalledWith(false);
  expect(onSwitchConfig).toHaveBeenCalledWith({ agent_id: 7, model: "sonnet" });
});

it("已有会话保留缓存提示，搜索其他 Harness 的模型时禁止切换", async () => {
  const { onSwitchConfig } = renderModels("oauth");
  const search = await screen.findByRole("searchbox", { name: "搜索模型" });
  expect(screen.getByTestId("agent-switch-cache-warning")).toBeVisible();
  fireEvent.change(search, { target: { value: "gpt" } });
  const locked = screen.getByTestId("agent-option-agent:8:gpt");
  expect(locked).toBeDisabled();
  expect(locked).toHaveTextContent("已有会话不能跨 Harness 切换");
  fireEvent.click(locked);
  expect(onSwitchConfig).not.toHaveBeenCalled();
});

it("预览直连模型时只显示目录中支持的推理强度", async () => {
  const { onSwitchConfig } = renderModels("oauth");
  fireEvent.focus(await screen.findByTestId("agent-option-agent:7:sonnet"));
  const panel = within(screen.getByTestId("agent-effort-panel"));
  expect(panel.queryByRole("radio", { name: "中" })).not.toBeInTheDocument();
  fireEvent.click(panel.getByRole("radio", { name: "最高" }));
  expect(onSwitchConfig).toHaveBeenCalledWith({ agent_id: 7, model: "sonnet", reasoning_effort: "max" });
});

it("斜穿 opus 进入强度栏后仍提交高亮的 sonnet，垂直移动和键盘聚焦即时切换", async () => {
  const { onSwitchConfig } = renderModels("oauth");
  const sonnet = (await screen.findByTestId("agent-option-agent:7:sonnet")).closest("li")!;
  const opus = screen.getByTestId("agent-option-agent:7:opus");
  const panel = screen.getByTestId("agent-effort-panel");
  vi.spyOn(panel, "getBoundingClientRect").mockReturnValue(new DOMRect(300, 0, 120, 200));
  fireEvent.mouseEnter(sonnet, { clientX: 100, clientY: 50 });
  fireEvent.mouseEnter(opus, { clientX: 100, clientY: 80 });
  expect(opus.closest("li")).toHaveAttribute("data-previewed", "true");
  fireEvent.mouseEnter(sonnet, { clientX: 100, clientY: 50 });
  fireEvent.mouseMove(sonnet, { clientX: 140, clientY: 60 });
  fireEvent.mouseEnter(opus, { clientX: 200, clientY: 90 });
  expect(sonnet).toHaveAttribute("data-previewed", "true");
  fireEvent.mouseEnter(panel, { clientX: 310, clientY: 145 });
  fireEvent.click(within(panel).getByRole("radio", { name: "高" }));
  expect(onSwitchConfig).toHaveBeenCalledWith({ agent_id: 7, model: "sonnet", reasoning_effort: "high" });
  fireEvent.focus(opus);
  expect(opus.closest("li")).toHaveAttribute("data-previewed", "true");
});

it("斜向移动后停在下一行 150ms 则切换预览，进入强度栏则取消待切换", async () => {
  renderModels("oauth");
  const sonnet = await screen.findByTestId("agent-option-agent:7:sonnet");
  const opus = screen.getByTestId("agent-option-agent:7:opus");
  const panel = screen.getByTestId("agent-effort-panel");
  vi.spyOn(panel, "getBoundingClientRect").mockReturnValue(new DOMRect(300, 0, 120, 200));
  vi.useFakeTimers();
  try {
    fireEvent.mouseEnter(sonnet, { clientX: 100, clientY: 50 });
    fireEvent.mouseEnter(opus, { clientX: 200, clientY: 90 });
    act(() => { vi.advanceTimersByTime(150); });
    expect(opus.closest("li")).toHaveAttribute("data-previewed", "true");
    fireEvent.mouseEnter(sonnet, { clientX: 100, clientY: 50 });
    fireEvent.mouseEnter(opus, { clientX: 200, clientY: 90 });
    fireEvent.mouseEnter(panel, { clientX: 310, clientY: 145 });
    act(() => { vi.advanceTimersByTime(200); });
    expect(sonnet.closest("li")).toHaveAttribute("data-previewed", "true");
  } finally {
    vi.useRealTimers();
  }
});

it("推理强度位于模型面板右侧：未知模型仅给低中高且不含关闭，ACP 按原生选项展示，明确不支持时隐藏", async () => {
  const user = userEvent.setup();
  vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ agents: [], provider_groups: [] });
  const onSwitchConfig = vi.fn().mockResolvedValue(true);
  const onOpenChange = vi.fn();
  const config: AgentSessionConfig = {
    agent_id: 7, model: "unknown", reasoning_effort: null, permission_mode: "auto",
    connection_missing: false, account_changed: false, archived_readonly: false, capabilities: null,
    reasoning_efforts_known: false, allowed_reasoning_efforts: [], hide_reasoning_effort: false,
  };
  const picker = (sessionConfig: AgentSessionConfig) => <AgentModelPicker anchor={createRef()} sessionConfig={sessionConfig}
    hasExistingSession disabled={false} switching={false} pickerOpen
    onPickerOpenChange={onOpenChange} onSwitchConfig={onSwitchConfig} />;
  const view = render(picker(config));
  expect(screen.getByTestId("agent-trigger-effort")).toHaveTextContent("中");
  const radios = await screen.findAllByRole("radio");
  expect(radios.map((el) => el.textContent)).toEqual(["低", "中", "高"]);
  expect(screen.queryByRole("radio", { name: "关闭" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("radio", { name: "高" }));
  expect(onSwitchConfig).toHaveBeenCalledWith({ reasoning_effort: "high" });
  expect(onOpenChange).toHaveBeenCalledWith(false);
  view.rerender(picker({ ...config, capabilities: {
    engine_kind: "acp", native_reasoning_efforts: { low: "minimal", high: "high" },
    supported_permission_modes: ["auto"],
  } as AgentSessionConfig["capabilities"] }));
  expect(screen.getByTestId("agent-trigger-effort")).toHaveTextContent("minimal");
  expect(await screen.findAllByRole("radio")).toHaveLength(2);
  view.rerender(picker({ ...config, reasoning_efforts_known: true, hide_reasoning_effort: true }));
  expect(screen.queryByTestId("agent-trigger-effort")).not.toBeInTheDocument();
  expect(screen.queryByTestId("agent-effort-panel")).not.toBeInTheDocument();
});
