import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { ScriptPreviewPanel } from "./ScriptPreviewPanel";
import { API } from "@/api";
import type { MentionLookup } from "@/hooks/useUnitPromptHighlight";
import type { ScriptPreview } from "@/types";

const LOOKUP: MentionLookup = { 张三: "character", 酒馆: "scene" };

function mkPreview(overrides: Partial<ScriptPreview> = {}): ScriptPreview {
  return {
    utterances: [{ index: 1, kind: "dialogue", speaker: "张三", text: "我来了" }],
    warnings: [],
    ...overrides,
  };
}

function renderPanel(text: string) {
  return render(
    <ScriptPreviewPanel projectName="demo" episode={1} text={text} lookup={LOOKUP} />,
  );
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("ScriptPreviewPanel", () => {

  it("aborts an in-flight request as soon as the body changes", async () => {
    const signals: (AbortSignal | undefined)[] = [];
    vi.spyOn(API, "previewReferenceScript").mockImplementation((_p, _e, _t, opts) => {
      signals.push(opts?.signal);
      return new Promise(() => {});
    });

    const { rerender } = renderPanel("中景。");
    await vi.advanceTimersByTimeAsync(500);
    expect(signals).toHaveLength(1);
    expect(signals[0]?.aborted).toBe(false);

    rerender(<ScriptPreviewPanel projectName="demo" episode={1} text="中景，改了" lookup={LOOKUP} />);
    expect(signals[0]?.aborted).toBe(true);
  });

  it("marks the derived panel stale while it catches up with an edit", async () => {
    vi.spyOn(API, "previewReferenceScript").mockResolvedValue(
      mkPreview({ warnings: [{ key: "ref_warn_silent_model", message: "当前模型不发声" }] }),
    );
    const { rerender } = renderPanel("中景。");
    await vi.advanceTimersByTimeAsync(500);
    const warnList = await screen.findByRole("list", { name: /解析提示|Parse notices/ });
    expect(warnList).not.toHaveAttribute("aria-busy");

    rerender(<ScriptPreviewPanel projectName="demo" episode={1} text="中景，改了" lookup={LOOKUP} />);
    expect(warnList).toHaveAttribute("aria-busy", "true");
    expect(screen.getByText("当前模型不发声")).toBeInTheDocument();

    await vi.advanceTimersByTimeAsync(500);
    await waitFor(() => expect(warnList).not.toHaveAttribute("aria-busy"));
  });

  it("surfaces a failed preview request instead of showing stale derivations", async () => {
    const spy = vi
      .spyOn(API, "previewReferenceScript")
      .mockResolvedValueOnce(mkPreview())
      .mockRejectedValue(new Error("boom"));
    const { rerender } = renderPanel("中景。");
    await vi.advanceTimersByTimeAsync(500);
    await screen.findByText("第 1 句");

    rerender(<ScriptPreviewPanel projectName="demo" episode={1} text="中景，改了" lookup={LOOKUP} />);
    await vi.advanceTimersByTimeAsync(500);
    await waitFor(() => expect(spy).toHaveBeenCalledTimes(2));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/boom/);
    await waitFor(() => expect(screen.queryByText("第 1 句")).not.toBeInTheDocument());
  });
});
