import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { API } from "@/api";
import { useAssistantStore } from "@/stores/assistant-store";
import { useHarnessStatusStore } from "@/stores/harness-status-store";
import type { FailureObservation } from "@/types";
import { AgentFailureCard } from "./AgentFailureCard";

const failure: FailureObservation = {
  version: 1, phase: "startup", timestamp: "2026-01-01T00:00:00Z", project_name: "demo", session_id: null,
  summary: { key: "cli_version_unknown", source: "local_exception", type: "EngineCLIVersionUnknownError",
    message: "exit 1\n--version returned no output" },
  raw: { sdk_stderr: "invalid option" },
};

it("启动失败直接说明原因，展开后可复制完整诊断并重试", async () => {
  const user = userEvent.setup();
  const retry = vi.fn();
  render(<AgentFailureCard failure={failure} announce onRetry={retry} />);
  expect(screen.getByRole("alert")).toHaveAccessibleName("无法识别 Harness 版本");
  expect(screen.queryByText(/invalid option/)).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "详情" }));
  expect(await screen.findByText(/invalid option/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "复制诊断信息" }));
  expect(JSON.parse(await navigator.clipboard.readText())).toEqual(failure);
  expect(screen.getByRole("button", { name: "已复制诊断信息" })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "重试" }));
  expect(retry).toHaveBeenCalledOnce();
});

it("剪贴板写入失败时提示手动复制，并保留诊断内容", async () => {
  const user = userEvent.setup();
  vi.spyOn(navigator.clipboard, "writeText").mockRejectedValueOnce(new Error("denied"));
  render(<AgentFailureCard failure={failure} />);
  await user.click(screen.getByRole("button", { name: "详情" }));
  await user.click(screen.getByRole("button", { name: "复制诊断信息" }));
  expect(await screen.findByText("复制失败，请手动复制")).toBeVisible();
  expect(screen.getByText(/invalid option/)).toBeVisible();
});

it.each([
  ["rate_limit", "请求过于频繁，请稍后再试"],
  ["process_failed", "Agent 未完成本轮回复"],
])("历史轮次按阶段识别 %s，不把多行原文当作标题", (key, reason) => {
  render(<AgentFailureCard failure={{ ...failure, phase: "turn", summary: { ...failure.summary, key } }} onRetry={vi.fn()} />);
  expect(screen.getByRole("heading")).toHaveTextContent(reason);
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
});

afterEach(() => {
  useAssistantStore.setState({ sessionConfig: null });
  useHarnessStatusStore.getState().reset();
  vi.restoreAllMocks();
});

it("启动失败时检查当前会话的 Harness，更新后移除直达链接", async () => {
  useAssistantStore.setState({ sessionConfig: {
    engine_kind: "claude_code", agent_id: 1, model: null, reasoning_effort: null, permission_mode: "auto",
    connection_missing: false, account_changed: false, archived_readonly: false, capabilities: null,
    reasoning_efforts_known: false, allowed_reasoning_efforts: [], hide_reasoning_effort: true,
  } });
  const engine = {
    engine_kind: "claude_code", display_name: "Claude Code", in_use: true,
    installed: true, version: "2.1.0", latest_version: "2.1.357", update_status: "update_available" as const,
    checked_at: new Date().toISOString(),
    resolved_path: null, real_path: null, resolved_source: "managed" as const, explicit_path: null, manual_install_hint: "",
  };
  const check = vi.spyOn(API, "checkAgentCliUpdates").mockResolvedValue({ engines: [engine] });
  const view = render(<AgentFailureCard failure={failure} />);
  expect(await screen.findByRole("link", { name: "更新 Claude Code (2.1.357)" }))
    .toHaveAttribute("href", "/app/settings?section=agent-harness");
  expect(check).toHaveBeenCalledExactlyOnceWith({ force: false, signal: undefined });
  view.rerender(<AgentFailureCard failure={failure} engineKind="pi" />);
  expect(screen.queryByRole("link", { name: /更新/ })).not.toBeInTheDocument();
  view.unmount();
  useHarnessStatusStore.getState().updateEngine({ ...engine, update_status: "up_to_date" });
  render(<AgentFailureCard failure={failure} />);
  expect(screen.queryByRole("link", { name: /更新/ })).not.toBeInTheDocument();
  expect(check).toHaveBeenCalledOnce();
});

it("仅加载过本地状态但尚未检查更新时，失败卡片仍会触发非强制更新检查", async () => {
  const localEngine = {
    engine_kind: "claude_code", display_name: "Claude Code", in_use: true,
    installed: true, version: "2.1.0", latest_version: null, update_status: "unknown" as const,
    checked_at: null,
    resolved_path: null, real_path: null, resolved_source: "managed" as const, explicit_path: null, manual_install_hint: "",
  };
  vi.spyOn(API, "listAgentCliStatuses").mockResolvedValue({ engines: [localEngine] });
  await useHarnessStatusStore.getState().loadStatus();
  const check = vi.spyOn(API, "checkAgentCliUpdates").mockResolvedValue({
    engines: [{ ...localEngine, latest_version: "2.1.357", update_status: "update_available", checked_at: new Date().toISOString() }],
  });
  render(<AgentFailureCard failure={failure} engineKind="claude_code" />);
  expect(await screen.findByRole("link", { name: "更新 Claude Code (2.1.357)" })).toBeVisible();
  expect(check).toHaveBeenCalledOnce();
});
