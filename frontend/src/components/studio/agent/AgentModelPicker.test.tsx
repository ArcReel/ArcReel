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
  vi.spyOn(API, "getAgentModelCapabilities").mockResolvedValue({
    ...config, effective_model: "sonnet", entry_display_name: null,
  });
  vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({
    favorites: ["agent:7"],
    agents: [{
      id: 7, account_ref: null, state_dir: null, created_at: null, provider_id: source === "provider" ? "anthropic" : null, wire_protocol: null,
      reasoning_effort: null, health_status: "ready", eligible_models: ["sonnet", "opus"], display_name: "Claude", source_kind: source, engine_kind: "claude_code",
      billing_mode: "subscription", preset_id: null, account_label: null, plan_tier: null,
      model: source === "provider" ? null : "sonnet", models: ["sonnet", "opus"], cli_path: null, is_default: true,
    }],
    provider_groups: [],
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
  expect(screen.queryByTestId("agent-option-agent:7:opus")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("tab", { name: "Claude" }));
  const opus = screen.getByTestId("agent-option-agent:7:opus");
  expect(opus).toHaveAttribute("aria-current", "true");
  fireEvent.click(within(opus.closest("li")!).getByRole("button", { pressed: false }));
  expect(star).toHaveBeenCalledWith(["agent:7:sonnet", "agent:7:opus"]);
  const manage = screen.getByRole("link", { name: "管理 Agent" });
  expect(manage).toHaveAttribute("href", "/app/settings?section=arcreel-agent");
  fireEvent.click(manage);
  expect(openChange).toHaveBeenCalledWith(false);
  fireEvent.click(screen.getByTestId("agent-option-agent:7:sonnet"));
  expect(onSwitchConfig).toHaveBeenCalledWith({ agent_id: 7, model: "sonnet" });
});
