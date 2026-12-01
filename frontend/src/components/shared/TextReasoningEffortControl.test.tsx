import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";
import { clearTextModelCapabilitiesCache } from "@/hooks/useTextModelCapabilities";
import { TextReasoningEffortControl } from "./TextReasoningEffortControl";

describe("TextReasoningEffortControl", () => {
  beforeEach(() => {
    clearTextModelCapabilitiesCache();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("hides selector when model is known to not support explicit reasoning efforts, while keeping test button", async () => {
    vi.spyOn(API, "getTextModelCapabilities").mockResolvedValue({
      provider_id: "openai",
      model_id: "legacy-chat",
      endpoint: "openai-chat",
      expressible_efforts: ["off", "low", "medium", "high", "xhigh", "max"],
      reasoning_efforts_known: true,
      allowed_reasoning_efforts: [],
    });

    render(
      <TextReasoningEffortControl
        mode="global"
        tierKey="simple"
        tierLabel="简单任务"
        effectiveBackend="openai/legacy-chat"
        value=""
        onChange={vi.fn()}
      />,
    );

    await waitFor(() => {
      expect(screen.queryByTestId("text-reasoning-select-simple")).not.toBeInTheDocument();
    });
    expect(screen.getByTestId("text-model-test-btn-simple")).toBeInTheDocument();
  });

  it("shows warning and reset action when project inherits an incompatible global effort", async () => {
    vi.spyOn(API, "getTextModelCapabilities").mockResolvedValue({
      provider_id: "gemini-aistudio",
      model_id: "gemini-2.5-flash",
      endpoint: "gemini-generate",
      expressible_efforts: ["low", "medium", "high"],
      reasoning_efforts_known: false,
      allowed_reasoning_efforts: ["low", "medium", "high"],
    });
    const onChange = vi.fn();

    render(
      <TextReasoningEffortControl
        mode="project"
        tierKey="complex"
        tierLabel="复杂任务"
        effectiveBackend="gemini-aistudio/gemini-2.5-flash"
        value=""
        inheritedValue="max"
        onChange={onChange}
      />,
    );

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "切为默认（不传参）" })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: "切为默认（不传参）" }));
    expect(onChange).toHaveBeenCalledWith("default");
  });

  it("prompts cost confirmation before running text model test and displays accepted message without mutating value", async () => {
    vi.spyOn(API, "getTextModelCapabilities").mockResolvedValue({
      provider_id: "custom-1",
      model_id: "relay-model",
      endpoint: "ark-chat",
      expressible_efforts: ["off", "low", "medium", "high"],
      reasoning_efforts_known: false,
      allowed_reasoning_efforts: ["off", "low", "medium", "high"],
    });
    const testSpy = vi.spyOn(API, "testTextModel").mockResolvedValue({
      success: true,
      message: "该端点接受了本次请求",
      endpoint: "ark-chat",
      reasoning_effort: "high",
      latency_ms: 120,
    });
    const onChange = vi.fn();

    render(
      <TextReasoningEffortControl
        mode="global"
        tierKey="complex"
        tierLabel="复杂任务"
        effectiveBackend="custom-1/relay-model"
        value="high"
        onChange={onChange}
      />,
    );

    fireEvent.click(screen.getByTestId("text-model-test-btn-complex"));
    expect(await screen.findByText(/可能产生少量费用/)).toBeInTheDocument();
    expect(testSpy).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId("text-model-test-confirm-complex"));
    await waitFor(() => {
      expect(testSpy).toHaveBeenCalledWith({
        backend: "custom-1/relay-model",
        reasoning_effort: "high",
      });
    });
    expect(await screen.findByTestId("text-model-test-result-complex")).toHaveTextContent("该端点接受了本次请求");
    expect(onChange).not.toHaveBeenCalled();
  });
});
