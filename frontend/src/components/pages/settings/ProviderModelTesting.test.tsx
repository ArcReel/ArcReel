import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "@/i18n";
import { useEndpointCatalogStore } from "@/stores/endpoint-catalog-store";
import { API, ApiRequestError } from "@/api";
import type {
  FetchedProviderModel,
  ProviderModelDetail,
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

function detailOf(model: ProviderModelItem): ProviderModelDetail {
  return {
    model,
    multiplier: 1,
    provider_multiplier: 1,
    entry: null,
    entry_binding: null,
    capabilities: { media_type: model.media_type, editable: [], displayed: [], base: {}, overrides: {}, effective: {} },
    endpoint: null,
    resolution: null,
    path_overrides: null,
    requests: [],
    endpoint_options: [],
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

function fetchedOf(modelId: string): FetchedProviderModel {
  return {
    model_id: modelId,
    display_name: modelId,
    media_type: "text",
    recognized: true,
    model_key: modelId,
    matched_entry: null,
    endpoint: null,
    endpoint_by_media_type: null,
    is_default: false,
  };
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

  it("starts with all checkboxes unchecked and isolates list selection from FetchModelsDialog", async () => {
    const user = userEvent.setup();
    const disabled = item({ model_id: "text-2", display_name: "Text Two", enabled: false });
    vi.spyOn(API, "listProviderModels").mockResolvedValue({
      models: [ALL_MODALITY_MODELS[0], disabled],
      discoverable: true,
    });
    vi.spyOn(API, "discoverProviderModels").mockResolvedValue({
      not_applicable: false,
      reason: null,
      models: [fetchedOf("text-2")],
    });
    vi.spyOn(API, "addProviderModel").mockResolvedValue({
      model: { ...disabled, enabled: true },
      official: true,
    });

    render(<ProviderModelList providerId="acme" providerName="Acme" />);

    const checkboxes = await screen.findAllByRole("checkbox");
    expect(checkboxes).toHaveLength(2);
    for (const cb of checkboxes) expect(cb).not.toBeChecked();
    expect(screen.getByRole("button", { name: "测试已选（0）" })).toBeDisabled();

    await user.click(screen.getByRole("button", { name: "获取模型" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("checkbox", { name: /text-2/ })).toBeChecked();
    await user.click(within(dialog).getByRole("button", { name: "添加 1 个模型" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    for (const cb of screen.getAllByRole("checkbox")) expect(cb).not.toBeChecked();
    expect(screen.getByRole("button", { name: "测试已选（0）" })).toBeDisabled();
  });

  it("confirms costs and remote execution before sending one text test message", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "listProviderModels").mockResolvedValue({ models: [ALL_MODALITY_MODELS[0]], discoverable: false });
    const testModel = vi.spyOn(API, "testProviderModel").mockResolvedValue(probeResult());

    render(<ProviderModelList providerId="acme" providerName="Acme" />);
    const row = (await screen.findByText("Text One")).closest("li")!;
    await user.click(within(row).getByRole("button", { name: "测试" }));
    const dialog = within(await screen.findByRole("alertdialog"));
    expect(dialog.getByText("文本：1 个")).toBeVisible();
    expect(dialog.getByText(/文本模型发送测试消息/)).toBeVisible();
    expect(dialog.getByText(/可能计费或占用算力/)).toBeVisible();
    expect(dialog.getByText(/已发出的请求可能仍在供应商处执行并计费/)).toBeVisible();
    expect(testModel).not.toHaveBeenCalled();

    await user.click(dialog.getByRole("button", { name: "开始测试" }));
    expect(await within(row).findByText("连通正常")).toBeVisible();
    expect(testModel).toHaveBeenCalledWith("acme", "text-1", expect.anything());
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

  it("snapshots checked selection even when filter hides a checked model", async () => {
    const user = userEvent.setup();
    const models = [
      item({ model_id: "text-on", display_name: "Text On", enabled: true }),
      item({ model_id: "text-off", display_name: "Text Off", enabled: false }),
    ];
    vi.spyOn(API, "listProviderModels").mockResolvedValue({ models, discoverable: false });
    const testModel = vi.spyOn(API, "testProviderModel").mockResolvedValue(probeResult());

    render(<ProviderModelList providerId="acme" providerName="Acme" />);
    await screen.findByText("Text Off");

    await user.click(screen.getByRole("checkbox", { name: "勾选「Text On」" }));
    await user.click(screen.getByRole("checkbox", { name: "勾选「Text Off」" }));

    await user.click(screen.getByRole("button", { name: /已启用/ }));
    expect(screen.queryByText("Text Off")).not.toBeInTheDocument();
    expect(screen.getByText("另有 1 个已勾选模型被当前筛选隐藏")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "测试已选（2）" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText(/测试范围（共 2 个模型）/)).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "开始测试" }));

    await waitFor(() => expect(testModel).toHaveBeenCalledTimes(2));
    expect(testModel.mock.calls.map((c) => c[1]).sort()).toEqual(["text-off", "text-on"]);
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

  it("shows a discontinued media model as unsupported", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "listProviderModels").mockResolvedValue({
      models: [item({ model_id: "old", display_name: "Old image", media_type: "image" })],
      discoverable: false,
    });
    vi.spyOn(API, "createTrialRun").mockRejectedValue(new ApiRequestError("已下线", { error_code: "unsupported" }, 400));
    render(<ProviderModelList providerId="acme" providerName="Acme" />);
    const row = (await screen.findByText("Old image")).closest("li")!;
    await user.click(within(row).getByRole("button", { name: "测试" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "开始测试" }));
    expect(await within(row).findByText("暂不支持")).toBeInTheDocument();
    expect(within(row).getByText("已下线")).toBeInTheDocument();
  });

  it("displays trial-run busy state on 409 conflict and unsupported state cleanly", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "listProviderModels").mockResolvedValue({
      models: [
        item({ model_id: "img-busy", display_name: "Busy Image", media_type: "image" }),
        item({ model_id: "aud-unsup", display_name: "No Backend Audio", media_type: "audio" }),
      ],
      discoverable: false,
    });
    vi.spyOn(API, "createTrialRun").mockRejectedValue(
      new ApiRequestError("当前已有正在运行的模型测试", undefined, 409),
    );
    vi.spyOn(API, "testProviderModel").mockResolvedValue(
      probeResult({
        success: false,
        media_type: "audio",
        latency_ms: null,
        error_code: "unsupported",
        message: "该模型暂无可用的测试后端，暂不支持连接测试",
      }),
    );

    render(<ProviderModelList providerId="acme" providerName="Acme" />);
    const busyRow = (await screen.findByText("Busy Image")).closest("li")!;
    await user.click(within(busyRow).getByRole("button", { name: "测试" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "开始测试" }));

    await waitFor(() => expect(within(busyRow).getByText("已有测试在运行")).toBeInTheDocument());

    const unsupRow = screen.getByText("No Backend Audio").closest("li")!;
    await user.click(within(unsupRow).getByRole("button", { name: "测试" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "开始测试" }));

    await waitFor(() => expect(within(unsupRow).getByText("暂不支持")).toBeInTheDocument());
    expect(within(unsupRow).getByText("该模型暂无可用的测试后端，暂不支持连接测试")).toBeInTheDocument();
  });

  it("labels the detail sheet test control as targeting saved config when there are unsaved edits", async () => {
    const user = userEvent.setup();
    const model = item({ model_id: "saved-chat", display_name: "Saved Chat", media_type: "text", official: false });
    vi.spyOn(API, "listProviderModels").mockResolvedValue({ models: [model], discoverable: false });
    vi.spyOn(API, "getProviderModel").mockResolvedValue(detailOf(model));
    const testModel = vi.spyOn(API, "testProviderModel").mockResolvedValue(
      probeResult({
        truncated: true,
        response_preview: null,
        message: "连通正常（思考模型在极小测试输出预算内已正常响应并触发输出上限，未输出可见正文）",
      }),
    );

    render(<ProviderModelList providerId="acme" providerName="Acme" />);
    await user.click(await screen.findByRole("button", { name: /Saved Chat/ }));

    const sheet = await screen.findByRole("dialog");
    expect(await within(sheet).findByRole("button", { name: "发送测试消息" })).toBeInTheDocument();
    expect(within(sheet).queryByText(/未保存修改/)).not.toBeInTheDocument();

    const modelIdInput = within(sheet).getByRole("textbox", { name: "模型 ID" });
    fireEvent.change(modelIdInput, { target: { value: "unsaved-draft-chat" } });

    expect(within(sheet).getByRole("button", { name: "用已保存配置发送测试消息" })).toBeInTheDocument();
    expect(within(sheet).getByText("当前存在未保存修改，本次测试针对已保存配置执行。")).toBeInTheDocument();

    await user.click(within(sheet).getByRole("button", { name: "用已保存配置发送测试消息" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "开始测试" }));
    await waitFor(() => expect(testModel).toHaveBeenCalledWith("acme", "saved-chat", expect.anything()));
    expect(within(sheet).getByText("连通正常")).toBeInTheDocument();
    expect(within(sheet).getByText(/思考模型/)).toBeInTheDocument();
  });

  it("keeps the saved text model's message button and hint after choosing a video endpoint", async () => {
    const user = userEvent.setup();
    const model = item({ model_id: "relay", media_type: "text", official: false, endpoint: "chat" });
    vi.spyOn(API, "listProviderModels").mockResolvedValue({ models: [model], discoverable: false });
    vi.spyOn(API, "getProviderModel").mockResolvedValue({ ...detailOf(model), endpoint: "chat" });
    vi.spyOn(API, "listEndpointCatalog").mockResolvedValue({
      endpoints: [{
        key: "video",
        media_type: "video",
        family: "openai",
        kind: "declarative",
        source: "builtin",
        display_name_key: "",
        display_name: "Video generation",
        request_method: "POST",
        request_path_template: "/videos",
        image_capabilities: null,
        end_image_capable: false,
        size_fixed: false,
        duration_fixed: false,
        duration_frame_rate_missing: false,
        duration_tier_empty: false,
        native_resolution: null,
        requests: [],
      }],
    });

    render(<ProviderModelList providerId="custom-1" providerName="Relay" custom={{ id: 1, baseUrl: "", protocol: "openai" }} />);
    await user.click(await screen.findByRole("button", { name: /relay/i }));
    const sheet = within(await screen.findByRole("dialog"));
    const endpoint = await sheet.findByRole("combobox", { name: "调用端点" });
    await user.click(endpoint);
    await user.click(await screen.findByRole("option", { name: /Video generation/ }));

    expect(endpoint).toHaveTextContent("Video generation");
    expect(sheet.getByRole("button", { name: "用已保存配置发送测试消息" })).toBeEnabled();
    expect(sheet.getByText(i18n.t("dashboard:pm_test_message_hint"))).toBeVisible();
  });

  it("clears previous provider rows immediately when switching providers", async () => {
    const firstList = [item({ model_id: "old-model", display_name: "Old Model" })];
    const nextDeferred = deferred<{ models: ProviderModelItem[]; discoverable: boolean }>();
    vi.spyOn(API, "listProviderModels")
      .mockResolvedValueOnce({ models: firstList, discoverable: false })
      .mockReturnValueOnce(nextDeferred.promise);

    const { rerender } = render(<ProviderModelList providerId="provider-a" providerName="A" />);
    await screen.findByText("Old Model");

    rerender(<ProviderModelList providerId="provider-b" providerName="B" />);
    expect(screen.queryByText("Old Model")).not.toBeInTheDocument();

    await act(async () => {
      nextDeferred.resolve({ models: [item({ model_id: "new-model", display_name: "New Model" })], discoverable: false });
    });
    expect(await screen.findByText("New Model")).toBeInTheDocument();
  });

  it("keeps Stop accessible when list reload fails during a running test and folds raw trial-run detail behind localized guidance", async () => {
    const user = userEvent.setup();
    const model = item({ model_id: "img-1", display_name: "Img One", media_type: "image", official: false });
    vi.spyOn(API, "listProviderModels")
      .mockResolvedValueOnce({ models: [model], discoverable: false })
      .mockRejectedValueOnce(new Error("reload failed"));
    vi.spyOn(API, "getProviderModel").mockResolvedValue(detailOf(model));
    vi.spyOn(API, "updateProviderModel").mockResolvedValue(detailOf(model));
    vi.spyOn(API, "createTrialRun").mockResolvedValue(trialRun({ id: "run-keep", status: "running", model: "img-1" }));
    vi.spyOn(API, "getTrialRun").mockImplementation(() => new Promise(() => undefined));
    const cancel = vi.spyOn(API, "cancelTrialRun").mockResolvedValue(undefined);

    render(<ProviderModelList providerId="acme" providerName="Acme" />);
    const row = (await screen.findByText("Img One")).closest("li")!;
    await user.click(within(row).getByRole("button", { name: "测试" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "开始测试" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "停止" })).toBeInTheDocument());

    await user.click(within(row).getByRole("button", { name: /Img One/ }));
    const sheet = await screen.findByRole("dialog");
    const input = within(sheet).getByRole("textbox", { name: "模型 ID" });
    fireEvent.change(input, { target: { value: "img-1-renamed" } });
    await user.click(within(sheet).getByRole("button", { name: /^保存$/ }));

    await screen.findByText(/reload failed/);
    const sheetStopBtn = within(sheet).getByRole("button", { name: "停止" });
    expect(sheetStopBtn).toBeInTheDocument();
    await user.click(sheetStopBtn);
    await waitFor(() => expect(cancel).toHaveBeenCalledWith("run-keep"));
  });

  it("renders localized summary and collapsible raw detail for failed media trial runs with known error codes", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "listProviderModels").mockResolvedValue({
      models: [item({ model_id: "comfy-i2i", display_name: "Comfy I2I", media_type: "image" })],
      discoverable: false,
    });
    vi.spyOn(API, "createTrialRun").mockResolvedValue(
      trialRun({
        id: "run-comfy-401",
        status: "failed",
        model: "comfy-i2i",
        media_type: "image",
        diagnostic_error_code: "auth_failed",
        error: "素材上传到 ComfyUI 失败：HTTP 401 Unauthorized",
      }),
    );

    render(<ProviderModelList providerId="acme" providerName="Acme" />);
    const row = (await screen.findByText("Comfy I2I")).closest("li")!;
    await user.click(within(row).getByRole("button", { name: "测试" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "开始测试" }));

    await waitFor(() => expect(within(row).getByText("鉴权失败，请检查供应商密钥或反向代理鉴权配置。")).toBeInTheDocument());
    expect(within(row).getByText("查看原始详情")).toBeInTheDocument();
    expect(within(row).getByText("素材上传到 ComfyUI 失败：HTTP 401 Unauthorized")).toBeInTheDocument();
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
