import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { createDeferred } from "@/test/deferred";
import { API } from "@/api";
import { TextReasoningEffortControl } from "./TextReasoningEffortControl";

describe("TextReasoningEffortControl", () => {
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
      expressible_efforts: ["off", "low", "medium", "high"],
      reasoning_efforts_known: false,
      allowed_reasoning_efforts: ["off", "low", "medium", "high"],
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

  it("disables selection until capabilities arrive and then applies the endpoint limits", async () => {
    const pending = createDeferred<Awaited<ReturnType<typeof API.getTextModelCapabilities>>>();
    vi.spyOn(API, "getTextModelCapabilities").mockReturnValue(pending.promise);
    render(<TextReasoningEffortControl mode="global" tierKey="simple" tierLabel="简单任务"
      effectiveBackend="custom-1/relay" value="" onChange={vi.fn()} />);
    const trigger = screen.getByTestId("text-reasoning-select-simple");
    expect(trigger).toBeDisabled();

    await act(async () => pending.resolve({
      provider_id: "custom-1", model_id: "relay", endpoint: "gemini-generate",
      expressible_efforts: ["low"], reasoning_efforts_known: false, allowed_reasoning_efforts: ["low"],
    }));
    expect(trigger).toBeEnabled();
    fireEvent.keyDown(trigger, { key: "ArrowDown" });
    expect(await screen.findByRole("option", { name: /最高/ })).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByRole("option", { name: "低" })).not.toHaveAttribute("aria-disabled", "true");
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
    expect(await screen.findByRole("button", { name: "切为默认（不传参）" })).toBeVisible();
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

  it("tracks pending tests separately for each target", async () => {
    vi.spyOn(API, "getTextModelCapabilities").mockResolvedValue({
      provider_id: "custom-1", model_id: "relay", endpoint: "openai-chat",
      expressible_efforts: [], reasoning_efforts_known: true, allowed_reasoning_efforts: [],
    });
    type Result = Awaited<ReturnType<typeof API.testTextModel>>;
    const first = createDeferred<Result>();
    const second = createDeferred<Result>();
    vi.spyOn(API, "testTextModel").mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    const control = (backend: string) => <TextReasoningEffortControl mode="global" tierKey="simple"
      tierLabel="简单任务" effectiveBackend={backend} value="" onChange={vi.fn()} />;
    const { rerender } = render(control("custom-1/a"));
    const button = () => screen.getByTestId("text-model-test-btn-simple");
    const start = async () => {
      fireEvent.click(button());
      fireEvent.click(await screen.findByTestId("text-model-test-confirm-simple"));
      expect(button()).toBeDisabled();
    };
    await start();
    rerender(control("custom-1/b"));
    expect(button()).toBeEnabled();
    await start();
    await act(async () => first.resolve({ success: true, message: "A completed" }));
    expect(button()).toBeDisabled();
    expect(screen.queryByText("A completed")).not.toBeInTheDocument();
    await act(async () => second.resolve({ success: true, message: "B completed" }));
    expect(button()).toBeEnabled();
    expect(screen.getByText("B completed")).toBeVisible();
  });

  it("refreshes capabilities on remount and keeps raw failure details collapsed", async () => {
    const lookup = vi.spyOn(API, "getTextModelCapabilities").mockResolvedValue({
      provider_id: "custom-1",
      model_id: "relay",
      endpoint: "openai-chat",
      expressible_efforts: ["low"],
      reasoning_efforts_known: true,
      allowed_reasoning_efforts: ["low"],
    });
    vi.spyOn(API, "testTextModel").mockResolvedValue({
      success: false,
      message: "请检查供应商连接后重试。",
      error_detail: "upstream rejected request",
    });
    const control = <TextReasoningEffortControl mode="global" tierKey="simple" tierLabel="简单任务"
      effectiveBackend="custom-1/relay" value="low" onChange={vi.fn()} />;
    const first = render(control);
    await waitFor(() => expect(lookup).toHaveBeenCalledTimes(1));
    first.unmount();
    render(control);
    await waitFor(() => expect(lookup).toHaveBeenCalledTimes(2));
    fireEvent.click(screen.getByTestId("text-model-test-btn-simple"));
    fireEvent.click(await screen.findByTestId("text-model-test-confirm-simple"));
    expect(await screen.findByText("请检查供应商连接后重试。")).toBeVisible();
    const detail = screen.getByText("upstream rejected request");
    expect(detail).not.toBeVisible();
    fireEvent.click(screen.getByText("详情"));
    expect(detail).toBeVisible();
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
    expect(screen.getByRole("region", { name: "测试文本模型连接" })).toHaveAttribute("tabindex", "0");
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
