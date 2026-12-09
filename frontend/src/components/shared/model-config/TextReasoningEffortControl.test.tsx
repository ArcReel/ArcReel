import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { createDeferred } from "@/test/deferred";
import { API } from "@/api";
import { TextReasoningEffortControl } from "./TextReasoningEffortControl";

describe("TextReasoningEffortControl", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("retries failed capability lookups and applies endpoint limits", async () => {
    const lookup = vi.spyOn(API, "getTextModelCapabilities")
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue({
        provider_id: "custom-1", model_id: "relay", endpoint: "ark-chat",
        expressible_efforts: ["low"], reasoning_efforts_known: false, allowed_reasoning_efforts: ["low"],
      });
    render(<TextReasoningEffortControl mode="global" tierKey="simple" tierLabel="简单任务"
      effectiveBackend="custom-1/relay" value="max" onChange={vi.fn()} />);

    expect(await screen.findByRole("alert")).toHaveTextContent("无法加载模型的推理强度选项");
    expect(screen.getByTestId("text-reasoning-select-simple")).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByRole("button", { name: "切为模型默认" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
    expect(lookup).toHaveBeenCalledTimes(2);
  });

  it("clears lookup failures on model changes and ignores late responses", async () => {
    const pending = createDeferred<Awaited<ReturnType<typeof API.getTextModelCapabilities>>>();
    const lookup = vi.spyOn(API, "getTextModelCapabilities")
      .mockRejectedValueOnce(new Error("offline"))
      .mockReturnValueOnce(pending.promise)
      .mockResolvedValueOnce({
        provider_id: "custom-1", model_id: "a", endpoint: "openai-chat",
        expressible_efforts: [], reasoning_efforts_known: true, allowed_reasoning_efforts: [],
      });
    const control = (backend: string) => <TextReasoningEffortControl mode="global" tierKey="simple"
      tierLabel="简单任务" effectiveBackend={backend} value="" onChange={vi.fn()} />;
    const { rerender } = render(control("custom-1/a"));
    expect(await screen.findByRole("alert")).toBeVisible();
    rerender(control("custom-1/b"));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    rerender(control("custom-1/a"));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await act(async () => pending.reject(new Error("late failure")));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByTestId("text-reasoning-select-simple")).not.toBeInTheDocument();
    expect(lookup).toHaveBeenCalledTimes(3);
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
    expect(screen.getByRole("region", { name: "发送测试消息？" })).toHaveAttribute("tabindex", "0");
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
