import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { API } from "@/api";
import { ProviderSection } from "@/components/studio/system-settings/ProviderSection";
import { useConfigStatusStore } from "@/stores/config-status-store";
import type { AgentSessionDefaultsResponse } from "@/types";
import type { AgentProviderGroup } from "@/types/agent/agent-connection";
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
  const favorite = vi.spyOn(API, "updateAgentModelFavorites").mockImplementation(async (favorites) => ({ favorites }));
  const defaults: AgentSessionDefaultsResponse = {
    connection_id: null, provider_id: "custom-37", model: "model-x", engine_kind: "claude_code", wire_protocol: "anthropic",
    permission_mode: "auto", reasoning_effort: null, reasoning_efforts_known: false, allowed_reasoning_efforts: [], hide_reasoning_effort: true,
  };
  vi.spyOn(API, "listAgentConnections").mockResolvedValue({ connections: [] });
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [] });
  vi.spyOn(API, "getAgentModelOptions").mockResolvedValue({ direct_connections: [], provider_groups: groups });
  vi.spyOn(API, "getAgentSessionDefaults").mockResolvedValue(defaults);
  const save = vi.spyOn(API, "updateAgentSessionDefaults").mockResolvedValue({ ...defaults, provider_id: "custom-8", model: "model-y", engine_kind: "pi", wire_protocol: "openai_chat" });

  render(<CredentialsSection />);
  expect(within(await screen.findByRole("article", { name: "#37 Twin" })).getByText("默认")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "添加 Agent" }));
  expect(screen.getByRole("button", { name: "供应商模型", pressed: true })).toHaveTextContent("3 个供应商 · 4 个模型");
  const choice = screen.getByRole("combobox", { name: "供应商" });
  await user.click(choice);
  await user.click(await screen.findByRole("option", { name: "#8 Twin" }));
  expect(choice).toHaveTextContent("#8 Twin");
  await user.click(screen.getByRole("button", { name: "收藏 Model X" }));
  expect(favorite).toHaveBeenCalledWith(["provider:custom-8:model-x"]);
  await user.click(screen.getByRole("combobox", { name: "默认模型" }));
  await user.click(await screen.findByRole("option", { name: "Model Y" }));
  await user.click(screen.getByRole("button", { name: "设为默认" }));
  expect(save).toHaveBeenCalledWith(expect.objectContaining({ provider_id: "custom-8", model: "model-y", engine_kind: "pi", wire_protocol: "openai_chat" }));
  expect(await screen.findByRole("heading", { name: "#8 Twin" })).toBeVisible();
  expect(screen.getByText("#8 Twin · model-y")).toBeVisible();
  const selected = screen.getByRole("article", { name: "#8 Twin" });
  await user.click(within(selected).getByRole("button", { name: "编辑" }));
  expect(screen.getByRole("link", { name: "管理接入方案" })).toHaveAttribute("href", expect.stringContaining("custom=8"));
});
