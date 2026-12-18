import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";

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
