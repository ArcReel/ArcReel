import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { EvaluationFlag, MediaEvaluation } from "@/types/media-evaluation";
import { MediaInspectionCard } from "./MediaInspectionCard";

const evaluation: EvaluationFlag & MediaEvaluation = {
  resource_type: "videos", version: 7, verdict: "trim_recoverable", tags: ["tail_decay"],
  recommended_out_sec: 3.791, score: 3, confidence: 1, auto_selected: false, dismissed: false,
};

it("待检时只显示进度，通过或忽略后不占位", () => {
  const view = (flag: EvaluationFlag) => <MediaInspectionCard evaluation={flag} onDismiss={vi.fn()} />;
  const { container, rerender } = render(view({ resource_type: "videos", version: 7, evaluation_state: "pending" }));
  expect(screen.getByRole("status")).toHaveTextContent("质检中…");
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  rerender(view({ ...evaluation, verdict: "pass" }));
  expect(container).toBeEmptyDOMElement();
  rerender(view({ ...evaluation, dismissed: true }));
  expect(container).toBeEmptyDOMElement();
});

it("显示媒体名称、版本和每项缺陷，忽略提交期间防止重复操作", () => {
  const onDismiss = vi.fn(() => new Promise<void>(() => {}));
  const flag = { ...evaluation, verdict: "defect" as const, tags: ["visual_defect", "tail_decay", "dialogue_cutoff"], recommended_out_sec: null };
  render(<MediaInspectionCard evaluation={flag} subject="视频" onDismiss={onDismiss} />);
  expect(screen.getByText("视频")).toBeVisible();
  expect(screen.getByText("v7")).toBeVisible();
  expect(screen.getByText("片尾存在画面损坏，未能自动定位安全切点")).toBeVisible();
  expect(screen.getByText("音频未完整说出预期台词")).toBeVisible();
  expect(screen.getByText("画面主体存在明显崩坏或畸变")).toBeVisible();
  expect(screen.getAllByRole("button")).toHaveLength(1);
  const dismiss = screen.getByRole("button", { name: "忽略" });
  fireEvent.click(dismiss);
  expect(onDismiss).toHaveBeenCalledWith(flag);
  expect(dismiss).toBeDisabled();
});

it.each([[3.791, "3.79s"], [3.8, "3.8s"]])("显示建议切点 %s，无裁剪操作时只能忽略", (out, label) => {
  render(<MediaInspectionCard evaluation={{ ...evaluation, recommended_out_sec: out }} onDismiss={vi.fn()} />);
  expect(screen.getByText(`约 ${label} 起画面异常，前段画面与声音完好，可在剪辑时裁掉`)).toBeVisible();
  expect(screen.getAllByRole("button")).toEqual([screen.getByRole("button", { name: "忽略" })]);
});

it("禁用裁剪或正在忽略时不能提交裁剪", () => {
  const onDismiss = vi.fn(() => new Promise<void>(() => {}));
  const view = (disabled: boolean) => <MediaInspectionCard evaluation={evaluation} onDismiss={onDismiss}
    trimAction={{ recommendedOutSec: 3.791, disabled, onApply: vi.fn() }} />;
  const { rerender } = render(view(true));
  const trim = screen.getByRole("button", { name: "裁至 3.79s" });
  expect(screen.getByText("3.79s 起尾段异常")).toBeVisible();
  expect(screen.queryByText(/可在剪辑时裁掉/)).not.toBeInTheDocument();
  expect(trim).toBeDisabled();
  rerender(view(false));
  expect(trim).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "忽略" }));
  expect(trim).toBeDisabled();
});
