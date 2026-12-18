import userEvent from "@testing-library/user-event";
import { createRef } from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { API } from "@/api";
import type { AgentSessionConfig } from "@/types";
import AgentModelPicker from "./AgentModelPicker";

it.each(["oauth", "provider"] as const)("%s 的旧收藏指向默认模型，支持切换和收藏其他模型", async (source) => {
  const config: AgentSessionConfig = {
    source_kind: "direct", engine_kind: "claude_code", agent_id: 7, model: "opus",
    reasoning_effort: null, permission_mode: "auto", connection_missing: false, account_changed: false,
    archived_readonly: false, capabilities: null, reasoning_efforts_known: false,
    allowed_reasoning_efforts: [], hide_reasoning_effort: false,
  };
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue(config);
  vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({
    favorites: ["agent:7"],
    agents: [{
      id: 7, account_ref: null, state_dir: null, created_at: null, provider_id: source === "provider" ? "anthropic" : null, wire_protocol: null,
      reasoning_effort: null, health_status: "ready", eligible_models: ["sonnet", "opus"], display_name: "Claude", source_kind: source, engine_kind: "claude_code",
      billing_mode: "subscription", preset_id: null, account_label: null, plan_tier: null,
      model: source === "provider" ? null : "sonnet", models: ["sonnet", "opus"], cli_path: null, is_default: true,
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
  const favorite = await screen.findByTestId("agent-option-agent:7:sonnet");
  expect(within(favorite.closest("li")!).getByRole("button", { pressed: true })).toBeVisible();
  expect(screen.getByRole("tab", { name: "Claude" })).toHaveAttribute("aria-selected", "true");
  const opus = screen.getByTestId("agent-option-agent:7:opus");
  expect(opus).toHaveTextContent(source === "provider" ? "Same nameopus" : "opus");
  expect(opus).toHaveAttribute("aria-current", "true");
  fireEvent.click(within(opus.closest("li")!).getByRole("button", { pressed: false }));
  expect(star).toHaveBeenCalledWith(["agent:7:sonnet", "agent:7:opus"]);
  const manage = screen.getByRole("link", { name: "管理 Agent" });
  expect(manage).toHaveAttribute("href", "/app/settings?section=arcreel-agent");
  fireEvent.click(manage);
  expect(openChange).toHaveBeenCalledWith(false);
  openChange.mockClear();
  fireEvent.click(screen.getByTestId("agent-option-agent:7:sonnet"));
  expect(openChange).toHaveBeenCalledWith(false);
  expect(onSwitchConfig).toHaveBeenCalledWith({ agent_id: 7, model: "sonnet" });
});

it("未知模型显示具体档位，ACP 按原生选项展示，明确不支持时隐藏", async () => {
  const user = userEvent.setup();
  vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ agents: [], provider_groups: [] });
  const onSwitchConfig = vi.fn().mockResolvedValue(true);
  const config: AgentSessionConfig = {
    agent_id: 7, model: "unknown", reasoning_effort: null, permission_mode: "auto",
    connection_missing: false, account_changed: false, archived_readonly: false, capabilities: null,
    reasoning_efforts_known: false, allowed_reasoning_efforts: [], hide_reasoning_effort: false,
  };
  const picker = (sessionConfig: AgentSessionConfig) => <AgentModelPicker anchor={createRef()} sessionConfig={sessionConfig}
    hasExistingSession disabled={false} switching={false} pickerOpen={false}
    onPickerOpenChange={vi.fn()} onSwitchConfig={onSwitchConfig} />;
  const view = render(picker(config));
  await user.click(screen.getByRole("button", { name: /推理强度.*中/ }));
  expect(await screen.findAllByRole("menuitemradio")).toHaveLength(6);
  await user.click(screen.getByRole("menuitemradio", { name: "高" }));
  expect(onSwitchConfig).toHaveBeenCalledWith({ reasoning_effort: "high" });
  view.rerender(picker({ ...config, capabilities: {
    engine_kind: "acp", native_reasoning_efforts: { low: "minimal", high: "high" },
    supported_permission_modes: ["auto"],
  } as AgentSessionConfig["capabilities"] }));
  await user.click(screen.getByRole("button", { name: /推理强度.*minimal/ }));
  expect(await screen.findAllByRole("menuitemradio")).toHaveLength(2);
  await user.keyboard("{Escape}");
  view.rerender(picker({ ...config, reasoning_efforts_known: true, hide_reasoning_effort: true }));
  expect(screen.queryByRole("button", { name: /推理强度/ })).not.toBeInTheDocument();
});
