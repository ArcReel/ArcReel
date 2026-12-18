import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "@/i18n";
import { useAppStore } from "@/stores/app-store";
import { useEndpointCatalogStore } from "@/stores/endpoint-catalog-store";
import { API } from "@/api";
import type {
  ProviderModelItem,
  ProviderModelTestResult,
  TrialRunInfo,
} from "@/types";
import { ProviderModelList } from "./ProviderModelList";
import { MODEL_TEST_BATCH_CONCURRENCY } from "./useModelConnectionTests";

function item(overrides: Partial<ProviderModelItem> & Pick<ProviderModelItem, "model_id">): ProviderModelItem {
  return {
    api_model_name: overrides.model_id,
    display_name: null,
    media_type: "text",
    enabled: true,
    is_default: false,
    official: true,
    flags: [],
    price: null,
    lifecycle: { status: "available", shutdown_date: null, successor: null },
    endpoint: null,
    min_app_version: null,
    min_app_version_satisfied: true,
    ...overrides,
  };
}


function trialRun(overrides: Partial<TrialRunInfo> & Pick<TrialRunInfo, "id" | "status" | "model">): TrialRunInfo {
  return {
    provider: "acme",
    media_type: "image",
    created_at: 1000,
    finished_at: overrides.status === "succeeded" || overrides.status === "failed" ? 1001.25 : null,
    api_call_id: 1,
    provider_job_id: null,
    stages: {},
    request: null,
    submit_response: null,
    poll_responses: [],
    result_response: null,
    extractions: {},
    video_url: null,
    duration_seconds: null,
    error: null,
    error_code: null,
    diagnostic_error_code: null,
    error_action: null,
    has_artifact: overrides.status === "succeeded",
    ...overrides,
  };
}

function probeResult(overrides: Partial<ProviderModelTestResult> = {}): ProviderModelTestResult {
  return {
    success: true,
    media_type: "text",
    latency_ms: 120,
    error_code: null,
    message: "连通正常",
    truncated: false,
    response_preview: "OK",
    api_call_id: 10,
    ...overrides,
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}


const ALL_MODALITY_MODELS: ProviderModelItem[] = [
  item({ model_id: "text-1", display_name: "Text One", media_type: "text" }),
  item({ model_id: "img-1", display_name: "Image One", media_type: "image" }),
  item({ model_id: "vid-1", display_name: "Video One", media_type: "video" }),
  item({ model_id: "aud-1", display_name: "Audio One", media_type: "audio" }),
];

describe("Unified model connection testing", () => {
  beforeEach(async () => {
    await act(async () => i18n.changeLanguage("zh"));
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    useEndpointCatalogStore.setState(useEndpointCatalogStore.getInitialState(), true);
  });

  it("keeps model actions available without the filter toolbar", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "listProviderModels")
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue({ models: [], discoverable: true });
    render(<ProviderModelList providerId="acme" providerName="Acme" />);
    const add = () => screen.getByRole("button", { name: "添加模型" });
    expect(add()).toBeEnabled();
    await screen.findByRole("alert");
    expect(add()).toBeEnabled();
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByRole("button", { name: "同步模型" })).toBeEnabled();
    expect(add()).toBeEnabled();
  });

  it("selects filtered rows, skips gated models and confirms only removable IDs", async () => {
    const user = userEvent.setup();
    const models = [
      ...ALL_MODALITY_MODELS,
      item({ model_id: "text-2", official: false, enabled: false }),
      item({ model_id: "text-3", min_app_version_satisfied: false }),
    ];
    vi.spyOn(API, "listProviderModels").mockResolvedValue({ models, discoverable: true });
    const batch = vi.spyOn(API, "batchProviderModels").mockResolvedValue(undefined);
    render(<ProviderModelList providerId="acme" providerName="Acme" />);
    await user.type(await screen.findByRole("searchbox"), "text");
    const all = screen.getByRole("checkbox", { name: "全选筛选结果" });
    await user.click(screen.getByRole("checkbox", { name: "勾选「Text One」" }));
    expect(all).toBePartiallyChecked();
    expect(screen.getByRole("button", { name: "删除（0）" })).toBeDisabled();
    await user.click(all);
    expect(all).toBeChecked();
    await user.click(screen.getByRole("button", { name: "启用" }));
    expect(batch).toHaveBeenCalledWith("acme", "enable", ["text-2"]);
    expect(useAppStore.getState().toast?.text).toBe("已启用 1 个模型");
    await user.click(screen.getByRole("button", { name: "停用" }));
    expect(batch).toHaveBeenCalledWith("acme", "disable", ["text-1"]);
    expect(useAppStore.getState().toast?.text).toBe("已停用 1 个模型");
    await user.click(screen.getByRole("button", { name: "删除（1）" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText("text-2")).toBeVisible();
    expect(within(dialog).queryByText("text-1")).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "删除" }));
    expect(batch).toHaveBeenCalledWith("acme", "delete", ["text-2"]);
    expect(useAppStore.getState().toast?.text).toBe("已删除 1 个模型");
  });

  it("syncs directly, reports the outcome and refreshes once", async () => {
    const user = userEvent.setup();
    const changed = vi.fn();
    vi.spyOn(API, "listProviderModels").mockResolvedValue({ models: [], discoverable: true });
    const sync = vi.spyOn(API, "syncProviderModels").mockResolvedValue({
      added: 2, updated: 1, removed: 0, skipped: ["unsupported"], warnings: ["region unavailable"],
    });
    render(<ProviderModelList providerId="acme" providerName="Acme" onModelsChanged={changed} />);
    await user.click(await screen.findByRole("button", { name: "同步模型" }));
    const dialog = await screen.findByRole("dialog");
    expect(sync).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: "同步模型" }));
    expect(await within(dialog).findByText("新增 2 · 更新 1 · 移除 0")).toBeVisible();
    expect(within(dialog).getByText("region unavailable")).toBeVisible();
    expect(changed).toHaveBeenCalledTimes(1);
    expect(sync).toHaveBeenCalledWith("acme");
  });

  it("combines media, name or ID search and enabled filters without losing batch selections", async () => {
    const user = userEvent.setup();
    const models = [
      ...ALL_MODALITY_MODELS,
      item({ model_id: "img-2", display_name: "Studio", media_type: "image", enabled: false }),
      item({ model_id: "text-2", display_name: "Studio Chat" }),
    ];
    vi.spyOn(API, "listProviderModels").mockResolvedValue({ models, discoverable: false });
    render(<ProviderModelList providerId="acme" providerName="Acme" />);
    const search = await screen.findByRole("searchbox");
    expect(screen.queryByRole("button", { name: /测试已选/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: "勾选「Image One」" }));
    await user.click(screen.getByRole("button", { name: "图片" }));
    await user.type(search, "STUDIO");
    expect(screen.getByText("Studio")).toBeInTheDocument();
    expect(screen.queryByText("Studio Chat")).not.toBeInTheDocument();
    expect(screen.queryByText("Image One")).not.toBeInTheDocument();
    expect(screen.getByText(/另有 1 个已勾选模型/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "已启用" }));
    expect(screen.getByText("未找到匹配模型")).toBeInTheDocument();
    await user.clear(search);
    await user.type(search, "IMG-1");
    expect(screen.getByRole("checkbox", { name: "勾选「Image One」" })).toBeChecked();
    await user.click(screen.getByRole("button", { name: "清空勾选" }));
    expect(screen.queryByRole("button", { name: /测试已选/ })).not.toBeInTheDocument();
  });

  it("requires billing confirmation before any request for media models and batch tests, showing count and modality breakdown", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "listProviderModels").mockResolvedValue({ models: ALL_MODALITY_MODELS, discoverable: false });
    const testModel = vi.spyOn(API, "testProviderModel").mockResolvedValue(probeResult({ media_type: "audio" }));
    const createTrial = vi
      .spyOn(API, "createTrialRun")
      .mockResolvedValue(trialRun({ id: "run-img-1", status: "succeeded", model: "img-1", media_type: "image" }));

    render(<ProviderModelList providerId="acme" providerName="Acme" />);
    await screen.findByText("Image One");

    const imageRow = screen.getByText("Image One").closest("li")!;
    await user.click(within(imageRow).getByRole("button", { name: "测试" }));

    const singleDialog = await screen.findByRole("alertdialog");
    expect(within(singleDialog).getByText(/测试范围（共 1 个模型）/)).toBeInTheDocument();
    expect(within(singleDialog).getByText("图片：1 个")).toBeInTheDocument();
    expect(within(singleDialog).getByText(/可能计费或占用算力/)).toBeInTheDocument();
    expect(createTrial).not.toHaveBeenCalled();
    expect(testModel).not.toHaveBeenCalled();

    await user.click(within(singleDialog).getByRole("button", { name: "取消" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(createTrial).not.toHaveBeenCalled();

    const audioRow = screen.getByText("Audio One").closest("li")!;
    await user.click(within(audioRow).getByRole("button", { name: "测试" }));
    const audioDialog = await screen.findByRole("alertdialog");
    expect(within(audioDialog).getByText("音频：1 个")).toBeInTheDocument();
    expect(testModel).not.toHaveBeenCalled();
    await user.click(within(audioDialog).getByRole("button", { name: "开始测试" }));

    await waitFor(() => expect(testModel).toHaveBeenCalledWith("acme", "aud-1", expect.anything()));
    expect(within(audioRow).getByText("连通正常")).toBeInTheDocument();
    expect(within(audioRow).getByText("120 ms")).toBeInTheDocument();

    testModel.mockClear();
    createTrial.mockClear();
    await user.click(screen.getByRole("checkbox", { name: "勾选「Text One」" }));
    await user.click(screen.getByRole("checkbox", { name: "勾选「Image One」" }));
    await user.click(screen.getByRole("checkbox", { name: "勾选「Video One」" }));
    await user.click(screen.getByRole("button", { name: "测试已选（3）" }));

    const batchDialog = await screen.findByRole("alertdialog");
    expect(within(batchDialog).getByText(/测试范围（共 3 个模型）/)).toBeInTheDocument();
    expect(within(batchDialog).getByText("文本：1 个")).toBeInTheDocument();
    expect(within(batchDialog).getByText("图片：1 个")).toBeInTheDocument();
    expect(within(batchDialog).getByText("视频：1 个")).toBeInTheDocument();
    expect(testModel).not.toHaveBeenCalled();
    expect(createTrial).not.toHaveBeenCalled();
  });

  it("runs text and media models with bounded concurrency and stops queued work plus cancels all active trial runs", async () => {
    const user = userEvent.setup();
    const models: ProviderModelItem[] = [
      item({ model_id: "t1", display_name: "T1", media_type: "text" }),
      item({ model_id: "t2", display_name: "T2", media_type: "text" }),
      item({ model_id: "t3", display_name: "T3", media_type: "text" }),
      item({ model_id: "t4", display_name: "T4", media_type: "text" }),
      item({ model_id: "m1", display_name: "M1", media_type: "image" }),
      item({ model_id: "m2", display_name: "M2", media_type: "image" }),
      item({ model_id: "m3", display_name: "M3", media_type: "video" }),
      item({ model_id: "m4", display_name: "M4", media_type: "video" }),
    ];
    vi.spyOn(API, "listProviderModels").mockResolvedValue({ models, discoverable: false });

    let inFlightText = 0;
    let peakTextConcurrency = 0;
    const textDeferreds = new Map<string, ReturnType<typeof deferred<ProviderModelTestResult>>>();
    const testModel = vi.spyOn(API, "testProviderModel").mockImplementation((_pid, modelId) => {
      inFlightText += 1;
      peakTextConcurrency = Math.max(peakTextConcurrency, inFlightText);
      const d = deferred<ProviderModelTestResult>();
      textDeferreds.set(modelId, d);
      return d.promise.finally(() => {
        inFlightText -= 1;
      });
    });

    const createTrial = vi.spyOn(API, "createTrialRun").mockImplementation(async (payload) => {
      const modelId = payload.model_ref?.model_id ?? "unknown";
      return trialRun({ id: `run-${modelId}`, status: "running", model: modelId, media_type: "image" });
    });
    vi.spyOn(API, "getTrialRun").mockImplementation(() => new Promise(() => undefined));
    const cancelTrial = vi.spyOn(API, "cancelTrialRun").mockResolvedValue(undefined);

    render(<ProviderModelList providerId="acme" providerName="Acme" />);
    await screen.findByText("M4");

    for (const name of ["T1", "T2", "T3", "T4", "M1", "M2", "M3", "M4"]) {
      await user.click(screen.getByRole("checkbox", { name: `勾选「${name}」` }));
    }
    await user.click(screen.getByRole("button", { name: "测试已选（8）" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "开始测试" }));

    await waitFor(() => expect(testModel).toHaveBeenCalledTimes(MODEL_TEST_BATCH_CONCURRENCY));
    expect(peakTextConcurrency).toBe(MODEL_TEST_BATCH_CONCURRENCY);
    expect(textDeferreds.has("t4")).toBe(false);

    await waitFor(() => expect(createTrial).toHaveBeenCalledTimes(MODEL_TEST_BATCH_CONCURRENCY));
    expect(createTrial.mock.calls.map((c) => c[0].model_ref?.model_id)).toEqual(["m1", "m2", "m3"]);

    await act(async () => {
      textDeferreds.get("t1")!.resolve(probeResult({ latency_ms: 88 }));
    });
    const t1Row = screen.getByText("T1").closest("li")!;
    await waitFor(() => expect(within(t1Row).getByText("连通正常")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "停止" }));
    await waitFor(() => expect(cancelTrial).toHaveBeenCalledTimes(MODEL_TEST_BATCH_CONCURRENCY));
    expect(cancelTrial.mock.calls.map((c) => c[0]).sort()).toEqual(["run-m1", "run-m2", "run-m3"]);
    expect(createTrial).toHaveBeenCalledTimes(MODEL_TEST_BATCH_CONCURRENCY);
    expect(within(t1Row).getByText("连通正常")).toBeInTheDocument();
    const m4Row = screen.getByText("M4").closest("li")!;
    expect(within(m4Row).getByText("已停止")).toBeInTheDocument();
  });

  it("cancels a pending creation once Stop can identify the run", async () => {
    const user = userEvent.setup();
    const models = ["First", "Second", "Third", "Fourth"].map((name) =>
      item({ model_id: name.toLowerCase(), display_name: name, media_type: "image" }),
    );
    vi.spyOn(API, "listProviderModels").mockResolvedValue({ models, discoverable: false });
    const pendingFirst = deferred<TrialRunInfo>();
    const create = vi.spyOn(API, "createTrialRun").mockImplementation((payload) => {
      const modelId = payload.model_ref?.model_id ?? "";
      if (modelId === "first") return pendingFirst.promise;
      return Promise.resolve(trialRun({ id: `run-${modelId}`, model: modelId, status: "running" }));
    });
    vi.spyOn(API, "getTrialRun").mockImplementation(() => new Promise(() => undefined));
    const cancel = vi.spyOn(API, "cancelTrialRun").mockResolvedValue(undefined);
    render(<ProviderModelList providerId="acme" providerName="Acme" />);
    for (const model of models) {
      await user.click(await screen.findByRole("checkbox", { name: `勾选「${model.display_name}」` }));
    }
    await user.click(screen.getByRole("button", { name: "测试已选（4）" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "开始测试" }));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(MODEL_TEST_BATCH_CONCURRENCY));
    await user.click(screen.getByRole("button", { name: "停止" }));
    await act(async () => pendingFirst.resolve(trialRun({ id: "late", model: "first", status: "running" })));
    await waitFor(() => expect(cancel).toHaveBeenCalledWith("late"));
    expect(create).toHaveBeenCalledTimes(MODEL_TEST_BATCH_CONCURRENCY);
    expect(within(screen.getByText("First").closest("li")!).getByText("已停止")).toBeInTheDocument();
    expect(within(screen.getByText("Fourth").closest("li")!).getByText("已停止")).toBeInTheDocument();
  });

  it("surfaces a non-404 cancel failure instead of leaving the row marked stopped", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "listProviderModels").mockResolvedValue({
      models: [item({ model_id: "img-stop-fail", display_name: "Stop Fail", media_type: "image" })],
      discoverable: false,
    });
    vi.spyOn(API, "createTrialRun").mockResolvedValue(
      trialRun({ id: "run-stop-fail", status: "running", model: "img-stop-fail" }),
    );
    vi.spyOn(API, "getTrialRun").mockImplementation(() => new Promise(() => undefined));
    vi.spyOn(API, "cancelTrialRun").mockRejectedValue(new Error("network offline"));

    render(<ProviderModelList providerId="acme" providerName="Acme" />);
    const row = (await screen.findByText("Stop Fail")).closest("li")!;
    await user.click(within(row).getByRole("button", { name: "测试" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "开始测试" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "停止" })).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "停止" }));
    await waitFor(() => expect(within(row).getByText(/network offline/)).toBeInTheDocument());
    expect(within(row).queryByText("已停止")).not.toBeInTheDocument();
  });
});
