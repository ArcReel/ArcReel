import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { EvaluationFlag, MediaEvaluation } from "@/types/media-evaluation";
import { MediaInspectionCard } from "./MediaInspectionCard";

const evaluation: EvaluationFlag & MediaEvaluation = {
  resource_type: "videos", version: 7, verdict: "trim_recoverable", tags: ["tail_decay"],
  recommended_out_sec: 3.791, score: 3, confidence: 1, auto_selected: false, dismissed: false,
};

it("待检时只显示进度，通过或忽略后不占位", () => {
  const view = (flag: EvaluationFlag) => <MediaInspectionCard evaluation={flag} onDismiss={vi.fn()} onCompare={vi.fn()} />;
  const { container, rerender } = render(view({ resource_type: "videos", version: 7, evaluation_state: "pending" }));
  expect(screen.getByRole("status")).toHaveTextContent("质检中…");
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  rerender(view({ ...evaluation, verdict: "pass" }));
  expect(container).toBeEmptyDOMElement();
  rerender(view({ ...evaluation, dismissed: true }));
  expect(container).toBeEmptyDOMElement();
});

it("逐项列出缺陷，无切点时仍可对比版本，忽略提交期间防止重复操作", () => {
  const onCompare = vi.fn();
  const onDismiss = vi.fn(() => new Promise<void>(() => {}));
  const flag = { ...evaluation, verdict: "defect" as const, tags: ["visual_defect", "tail_decay", "dialogue_cutoff"], recommended_out_sec: null };
  render(<MediaInspectionCard evaluation={flag} onLocateTime={vi.fn()} onCompare={onCompare} onDismiss={onDismiss} />);
  expect(screen.getByText("质检提示 · v7")).toBeVisible();
  expect(screen.getAllByRole("listitem")).toHaveLength(3);
  expect(screen.getByText("片尾存在画面损坏，未能自动定位安全切点")).toBeVisible();
  expect(screen.getByText("音频未完整说出预期台词")).toBeVisible();
  expect(screen.getByText("画面主体存在明显崩坏或畸变")).toBeVisible();
  expect(screen.queryByRole("button", { name: /跳至|裁至/ })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "对比版本" }));
  expect(onCompare).toHaveBeenCalledOnce();
  const dismiss = screen.getByRole("button", { name: "忽略" });
  fireEvent.click(dismiss);
  expect(onDismiss).toHaveBeenCalledWith(flag);
  expect(dismiss).toBeDisabled();
});

it.each([[3.791, "3.79s"], [3.8, "3.8s"]])("显示秒数时取整到百分位，跳转时保留原值 %s", (out, label) => {
  const locate = vi.fn();
  render(<MediaInspectionCard evaluation={{ ...evaluation, recommended_out_sec: out }} onLocateTime={locate} onDismiss={vi.fn()} />);
  expect(screen.getByText(`约 ${label} 起画面异常，前段画面与声音完好，可在剪辑时裁掉`)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: `跳至 ${label} 查看` }));
  expect(locate).toHaveBeenCalledWith(out);
  expect(screen.queryByRole("button", { name: /裁至/ })).not.toBeInTheDocument();
});
