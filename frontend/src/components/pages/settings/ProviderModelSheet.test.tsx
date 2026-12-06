import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "@/i18n";
import { API } from "@/api";
import { useEndpointCatalogStore } from "@/stores/endpoint-catalog-store";
import { createDeferred } from "@/test/deferred";
import type { EndpointDescriptor, EndpointRequest, ProviderModelDetail, ProviderModelItem } from "@/types";
import { ProviderModelSheet, type CustomProviderContext } from "./ProviderModelSheet";

const VIDEO_ENDPOINT: EndpointDescriptor = {
  key: "newapi-video",
  media_type: "video",
  family: "openai",
  kind: "declarative",
  source: "builtin",
  display_name_key: "endpoint_newapi_video",
  display_name: "视频生成",
  request_method: "POST",
  request_path_template: "/v1/video/generations",
  image_capabilities: null,
  end_image_capable: true,
  size_fixed: false,
  duration_fixed: false,
  duration_frame_rate_missing: false,
  duration_tier_empty: false,
  native_resolution: null,
  requests: [],
};

const SUBMIT: EndpointRequest = {
  name: "submit",
  display_name_key: "cp_request_submit",
  default_path: "/videos",
  placeholders: ["model"],
  base_url_rule: "as_is",
};

const CUSTOM: CustomProviderContext = { id: 3, baseUrl: "https://relay.example.invalid", protocol: "openai" };

function item(overrides: Partial<ProviderModelItem> = {}): ProviderModelItem {
  return {
    model_id: "relay-video",
    api_model_name: "relay-video",
    display_name: null,
    media_type: "video",
    enabled: true,
    is_default: false,
    official: false,
    flags: ["unpriced"],
    price: null,
    lifecycle: { status: "available", shutdown_date: null, successor: null },
    endpoint: "newapi-video",
    min_app_version: null,
    min_app_version_satisfied: true,
    ...overrides,
  };
}

function unmatchedVideo(overrides: Partial<ProviderModelDetail> = {}): ProviderModelDetail {
  return {
    model: item(),
    multiplier: 1,
    provider_multiplier: 1,
    entry: null,
    entry_binding: null,
    capabilities: {
      media_type: "video",
      editable: ["durations", "duration_constraints", "resolutions", "first_frame", "last_frame", "has_audio_track"],
      displayed: ["durations", "duration_constraints", "resolutions", "first_frame", "last_frame", "has_audio_track"],
      base: {
        durations: [4, 8],
        duration_constraints: null,
        resolutions: null,
        first_frame: true,
        last_frame: true,
        has_audio_track: true,
      },
      overrides: {},
      effective: {},
    },
    endpoint: "newapi-video",
    resolution: null,
    path_overrides: null,
    requests: [],
    endpoint_options: [],
    ...overrides,
  };
}

function renderSheet(props: Partial<Parameters<typeof ProviderModelSheet>[0]> = {}) {
  const handlers = {
    onClose: vi.fn(),
    onSaved: vi.fn(),
    onRemoved: vi.fn(),
    onRequestModelTest: vi.fn(),
    onStopModelTest: vi.fn(),
  };
  render(
    <ProviderModelSheet
      providerId="custom-3"
      providerName="我的中转站"
      open={{ modelId: "relay-video", key: 1 }}
      custom={CUSTOM}
      testStates={{}}
      testingRunning={false}
      {...handlers}
      {...props}
    />,
  );
  return handlers;
}

function rowOf(label: string) {
  return screen.getByText(label, { selector: "span" }).closest("li")!;
}

describe("ProviderModelSheet", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useEndpointCatalogStore.setState(useEndpointCatalogStore.getInitialState(), true);
    vi.spyOn(API, "listEndpointCatalog").mockResolvedValue({ endpoints: [VIDEO_ENDPOINT] });
  });

  it("shows an unmatched video model by its endpoint's media type, with the runtime fallback as the original value, and saves a change", async () => {
    vi.spyOn(API, "getProviderModel").mockResolvedValue(unmatchedVideo());
    const update = vi.spyOn(API, "updateProviderModel").mockResolvedValue(
      unmatchedVideo({
        capabilities: { ...unmatchedVideo().capabilities, overrides: { durations: [5, 10] } },
      }),
    );
    const { onSaved } = renderSheet();

    const sheet = await screen.findByRole("dialog");
    await within(sheet).findByText("这个供应商支持的参数");
    expect(within(rowOf("可选时长")).getByText("4, 8 秒")).toBeInTheDocument();
    expect(within(rowOf("首帧")).getByText("支持")).toBeInTheDocument();
    expect(screen.queryByText("图片输入")).not.toBeInTheDocument();
    expect(screen.getByText("没有这个模型的能力和价格信息，调用费用会记为未定价。")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "修改「可选时长」" }));
    fireEvent.change(screen.getByRole("textbox", { name: "「可选时长」的值" }), { target: { value: "5, 10" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() =>
      expect(update).toHaveBeenCalledWith("custom-3", "relay-video", { capability_overrides: { durations: [5, 10] } }),
    );
    expect(onSaved).toHaveBeenCalledWith(expect.objectContaining({ model_id: "relay-video" }), "relay-video");
  });

  it("keeps a stored 512px on a custom image model while no longer suggesting it", async () => {
    const base = { text_to_image: true, image_to_image: false, max_reference_images: 0 };
    vi.spyOn(API, "getProviderModel").mockResolvedValue(
      unmatchedVideo({
        model: item({ media_type: "image", endpoint: "openai-images" }),
        endpoint: "openai-images",
        resolution: "512px",
        capabilities: { media_type: "image", editable: [], displayed: ["text_to_image"], base, overrides: {}, effective: base },
      }),
    );
    renderSheet();

    const input = await screen.findByRole("combobox", { name: "分辨率" });
    expect(input).toHaveValue("512px");
    const suggested = Array.from(document.querySelectorAll(`datalist[id="${input.getAttribute("list")}"] option`)).map(
      (o) => o.getAttribute("value"),
    );
    expect(suggested).toEqual(["1K", "2K", "4K"]);
  });

  it("saves and reads back the image reference limit override", async () => {
    const base = { text_to_image: true, image_to_image: false, max_reference_images: 0 };
    const detail = unmatchedVideo({
      model: item({ media_type: "image", endpoint: "openai-images" }),
      endpoint: "openai-images",
      capabilities: { media_type: "image", editable: ["image_to_image", "max_reference_images"],
        displayed: ["image_to_image", "max_reference_images"], base, overrides: {}, effective: base },
      entry: { ...veoDetail().entry!, maker: "xai", name: "grok-imagine-image", media_type: "image",
        display_name: "Image", facts: { text_to_image: true, image_to_image: true } },
    });
    const saved: ProviderModelDetail = { ...detail, capabilities: { ...detail.capabilities,
      overrides: { max_reference_images: 8 }, effective: { ...base, image_to_image: true, max_reference_images: 8 } } };
    vi.spyOn(API, "getProviderModel").mockResolvedValue(detail);
    const update = vi.spyOn(API, "updateProviderModel").mockResolvedValue(saved);
    renderSheet();
    await infoSection();
    const area = screen.getByRole("list");
    fireEvent.click(within(area).getByRole("button", { name: "修改「参考图上限」" }));
    fireEvent.change(within(area).getByRole("textbox", { name: "「参考图上限」的值" }), { target: { value: "8" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() =>
      expect(update).toHaveBeenCalledWith("custom-3", "relay-video", { capability_overrides: { max_reference_images: 8 } }),
    );
    expect(within(area).getByRole("textbox", { name: "「参考图上限」的值" })).toHaveValue("8");
  });

  it("clears the overrides when the last changed dimension is restored", async () => {
    vi.spyOn(API, "getProviderModel").mockResolvedValue(
      unmatchedVideo({ capabilities: { ...unmatchedVideo().capabilities, overrides: { durations: [5] } } }),
    );
    const update = vi.spyOn(API, "updateProviderModel").mockResolvedValue(unmatchedVideo());
    renderSheet();

    fireEvent.click(await screen.findByRole("button", { name: "恢复「可选时长」" }));
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => expect(update).toHaveBeenCalledWith("custom-3", "relay-video", { capability_overrides: null }));
  });

  it("blocks the save while a parameter is invalid", async () => {
    vi.spyOn(API, "getProviderModel").mockResolvedValue(unmatchedVideo());
    const update = vi.spyOn(API, "updateProviderModel");
    renderSheet();

    fireEvent.click(await screen.findByRole("button", { name: "修改「可选时长」" }));
    fireEvent.change(screen.getByRole("textbox", { name: "「可选时长」的值" }), { target: { value: "8-4" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("「这个供应商支持的参数」里有填写不正确的值。");
    expect(update).not.toHaveBeenCalled();
  });

  it("hints the final multiplier when the provider multiplier is not 1", async () => {
    vi.spyOn(API, "getProviderModel").mockResolvedValue(unmatchedVideo({ provider_multiplier: 0.8 }));
    renderSheet();

    fireEvent.change(await screen.findByRole("textbox", { name: "倍率" }), { target: { value: "0.5" } });

    expect(screen.getByText("再乘供应商倍率 0.8，最终为 0.4。")).toBeInTheDocument();
  });

  it("only offers enabling on an official model", async () => {
    vi.spyOn(API, "getProviderModel").mockResolvedValue({
      ...unmatchedVideo(),
      model: item({ model_id: "veo-3", official: true, endpoint: null, flags: [] }),
      multiplier: null,
      capabilities: { media_type: "video", editable: [], displayed: [], base: {}, overrides: {}, effective: {} },
      endpoint: null,
    });
    renderSheet({ providerId: "gemini-aistudio", providerName: "Gemini", custom: undefined, open: { modelId: "veo-3", key: 1 } });

    expect(await screen.findByText("内置模型的其他设置由官方维护。")).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: "启用" })).toBeInTheDocument();
    expect(screen.queryByRole("switch", { name: "设为默认" })).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "模型 ID" })).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "倍率" })).not.toBeInTheDocument();
    expect(screen.queryByText("这个供应商支持的参数")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /移除/ })).not.toBeInTheDocument();
  });

  it("shows the effective capabilities of an official model read-only", async () => {
    const effective = { durations: [4, 8], resolutions: null, last_frame: false, max_reference_images: 3 };
    vi.spyOn(API, "getProviderModel").mockResolvedValue({
      ...unmatchedVideo(),
      model: item({ model_id: "veo-3", official: true, endpoint: null, flags: [] }),
      multiplier: null,
      capabilities: { media_type: "video", editable: [], displayed: ["durations", "resolutions", "last_frame", "max_reference_images"], base: effective, overrides: {}, effective },
      endpoint: null,
    });
    renderSheet({ providerId: "gemini-aistudio", providerName: "Gemini", custom: undefined, open: { modelId: "veo-3", key: 1 } });

    expect(await screen.findByText("这个供应商支持的参数")).toBeInTheDocument();
    expect(screen.getByText("这些值跟随官方数据，不能修改。")).toBeInTheDocument();
    expect(within(rowOf("可选时长")).getByText("4, 8 秒")).toBeInTheDocument();
    expect(within(rowOf("分辨率")).getByText("未收录")).toBeInTheDocument();
    expect(within(rowOf("尾帧")).getByText("不支持")).toBeInTheDocument();
    expect(within(rowOf("参考图上限")).getByText("3")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^修改「/ })).not.toBeInTheDocument();
  });

  it("shows image-to-image as unsupported when the entry records zero reference images, as candidates and execution do", async () => {
    const effective = { text_to_image: true, image_to_image: false, max_reference_images: 0 };
    vi.spyOn(API, "getProviderModel").mockResolvedValue({
      ...unmatchedVideo(),
      model: item({ model_id: "grok-imagine-image", media_type: "image", official: true, endpoint: null, flags: [] }),
      multiplier: null,
      capabilities: {
        media_type: "image",
        editable: [],
        displayed: ["text_to_image", "image_to_image", "max_reference_images"],
        base: effective,
        overrides: {},
        effective,
      },
      endpoint: null,
    });
    renderSheet({ providerId: "grok", providerName: "Grok", custom: undefined, open: { modelId: "grok-imagine-image", key: 1 } });

    await screen.findByText("这个供应商支持的参数");
    expect(within(rowOf("文生图")).getByText("支持")).toBeInTheDocument();
    expect(within(rowOf("图生图")).getByText("不支持")).toBeInTheDocument();
    expect(within(rowOf("参考图上限")).getByText("0")).toBeInTheDocument();
  });

  it("shows text-to-image and image-to-image of a ComfyUI image model read-only, from its node bindings", async () => {
    const effective = { text_to_image: true, image_to_image: true, max_reference_images: 2 };
    vi.spyOn(API, "getProviderModel").mockResolvedValue({
      ...unmatchedVideo(),
      model: item({ model_id: "my-flux-workflow", media_type: "image", endpoint: "ce-7" }),
      capabilities: {
        media_type: "image",
        editable: [],
        displayed: ["text_to_image", "image_to_image", "max_reference_images"],
        base: effective,
        overrides: {},
        effective,
      },
      endpoint: "ce-7",
    });
    renderSheet({ open: { modelId: "my-flux-workflow", key: 1 } });

    await screen.findByText("这个供应商支持的参数");
    const rows = within(rowOf("文生图").closest("ul")!).getAllByRole("listitem").map((row) => row.textContent);
    expect(rows).toEqual(["文生图支持", "图生图支持", "参考图上限2"]);
    expect(screen.queryByRole("button", { name: /^修改「/ })).not.toBeInTheDocument();
  });

  it("warns that modified request URLs go back to default when the endpoint changes, and saves without them", async () => {
    const user = userEvent.setup();
    const requested = { ...VIDEO_ENDPOINT, requests: [SUBMIT] };
    vi.mocked(API.listEndpointCatalog).mockResolvedValue({
      endpoints: [requested, { ...requested, key: "xai-video", display_name: "xAI Video" }],
    });
    vi.spyOn(API, "getProviderModel").mockResolvedValue(
      unmatchedVideo({ path_overrides: { submit: "/api/videos" }, requests: [SUBMIT] }),
    );
    const update = vi.spyOn(API, "updateProviderModel").mockResolvedValue(unmatchedVideo());
    renderSheet();

    expect(await screen.findByRole("button", { name: "请求路径 /api/videos" })).toBeInTheDocument();
    await user.click(screen.getByRole("combobox", { name: "调用端点" }));
    await user.click(await screen.findByRole("option", { name: /xAI Video/ }));

    expect(screen.getByText("更换调用端点后，修改过的请求地址会恢复默认。")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "请求路径 /videos" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "修改「可选时长」" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() =>
      expect(update).toHaveBeenCalledWith("custom-3", "relay-video", { endpoint: "xai-video", path_overrides: null }),
    );
  });

  it("lets a model added under a builtin provider pick only that provider's endpoints", async () => {
    const user = userEvent.setup();
    const detail = unmatchedVideo({
      model: item({ model_id: "acme-video", api_model_name: "acme-video", endpoint: null }),
      endpoint: "minimax-hailuo-v1",
      endpoint_options: [
        { key: "minimax-hailuo-v1", display_name_key: "", display_name: "MiniMax 海螺" },
        { key: "minimax-h3", display_name_key: "", display_name: "MiniMax H3" },
      ],
    });
    vi.spyOn(API, "getProviderModel").mockResolvedValue(detail);
    const update = vi.spyOn(API, "updateProviderModel").mockResolvedValue(detail);
    renderSheet({ providerId: "minimax", providerName: "MiniMax", custom: undefined, open: { modelId: "acme-video", key: 1 } });

    await user.click(await screen.findByRole("combobox", { name: "调用端点" }));
    expect((await screen.findAllByRole("option")).map((option) => option.textContent)).toEqual(["MiniMax 海螺", "MiniMax H3"]);
    await user.click(screen.getByRole("option", { name: "MiniMax H3" }));

    expect(screen.getByText("调用端点已更换。保存后，再按新的调用端点修改这些参数。")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "在调用端点中打开" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(update).toHaveBeenCalledWith("minimax", "acme-video", { endpoint: "minimax-h3" }));
  });

  it("omits capability_overrides when a custom model switches endpoint so the server keeps compatible overrides", async () => {
    const user = userEvent.setup();
    const overrides = { durations: [5], has_audio_track: false, last_frame: true };
    const customDetail = unmatchedVideo({
      path_overrides: null,
      requests: [SUBMIT],
      capabilities: { ...unmatchedVideo().capabilities, overrides, effective: overrides },
    });
    const requested = { ...VIDEO_ENDPOINT, requests: [SUBMIT] };
    vi.mocked(API.listEndpointCatalog).mockResolvedValue({
      endpoints: [requested, { ...requested, key: "xai-video", display_name: "xAI Video" }],
    });
    vi.spyOn(API, "getProviderModel").mockResolvedValue(customDetail);
    const update = vi.spyOn(API, "updateProviderModel").mockResolvedValue(customDetail);
    renderSheet();

    await user.click(await screen.findByRole("combobox", { name: "调用端点" }));
    await user.click(await screen.findByRole("option", { name: /xAI Video/ }));
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(update).toHaveBeenCalledWith("custom-3", "relay-video", { endpoint: "xai-video" }));
  });

  it("omits capability_overrides when a builtin user-added model switches endpoint so the server keeps compatible overrides", async () => {
    const user = userEvent.setup();
    const overrides = { durations: [5], has_audio_track: false, last_frame: true };
    const builtinDetail = unmatchedVideo({
      model: item({ model_id: "acme-video", api_model_name: "acme-video", endpoint: null }),
      endpoint: "minimax-hailuo-v1",
      endpoint_options: [
        { key: "minimax-hailuo-v1", display_name_key: "", display_name: "MiniMax 海螺" },
        { key: "minimax-h3", display_name_key: "", display_name: "MiniMax H3" },
      ],
      capabilities: { ...unmatchedVideo().capabilities, overrides, effective: overrides },
    });
    vi.spyOn(API, "getProviderModel").mockResolvedValue(builtinDetail);
    const update = vi.spyOn(API, "updateProviderModel").mockResolvedValue(builtinDetail);
    renderSheet({ providerId: "minimax", providerName: "MiniMax", custom: undefined, open: { modelId: "acme-video", key: 1 } });

    await user.click(await screen.findByRole("combobox", { name: "调用端点" }));
    await user.click(await screen.findByRole("option", { name: "MiniMax H3" }));
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(update).toHaveBeenCalledWith("minimax", "acme-video", { endpoint: "minimax-h3" }));
  });

  it("opens the model's endpoint with a way back to this provider", async () => {
    vi.spyOn(API, "getProviderModel").mockResolvedValue(unmatchedVideo());
    renderSheet();

    expect(await screen.findByRole("link", { name: "在调用端点中打开" })).toHaveAttribute(
      "href",
      "/app/settings?section=endpoints&endpoint=newapi-video&from=3",
    );
  });

  it("confirms before removing, naming the settings and projects that use the model", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "getProviderModel").mockResolvedValue(unmatchedVideo());
    vi.spyOn(API, "getProviderModelReferences").mockResolvedValue({
      settings: ["default_video_backend"],
      projects: [{ name: "demo", title: "演示" }],
    });
    const remove = vi.spyOn(API, "removeProviderModel").mockResolvedValue();
    const { onRemoved, onClose } = renderSheet();

    await user.click(await screen.findByRole("button", { name: "从「我的中转站」移除" }));
    const dialog = await screen.findByRole("alertdialog", { name: "从「我的中转站」移除「relay-video」？" });
    expect(remove).not.toHaveBeenCalled();
    expect(await within(dialog).findByText("全局设置：默认视频模型")).toBeInTheDocument();
    expect(within(dialog).getByText("项目：演示")).toBeInTheDocument();

    await user.click(within(dialog).getByRole("button", { name: "移除" }));

    await waitFor(() => expect(onRemoved).toHaveBeenCalledWith("relay-video"));
    expect(remove).toHaveBeenCalledWith("custom-3", "relay-video");
    expect(onClose).toHaveBeenCalled();
  });

  it("enables removal only after the references have been looked up", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "getProviderModel").mockResolvedValue(unmatchedVideo());
    const references = createDeferred<{ settings: never[]; projects: never[] }>();
    vi.spyOn(API, "getProviderModelReferences").mockReturnValue(references.promise);
    renderSheet();

    await user.click(await screen.findByRole("button", { name: "从「我的中转站」移除" }));
    const dialog = await screen.findByRole("alertdialog", { name: "从「我的中转站」移除「relay-video」？" });
    expect(within(dialog).getByRole("button", { name: "移除" })).toBeDisabled();

    await act(async () => references.resolve({ settings: [], projects: [] }));
    expect(within(dialog).getByRole("button", { name: "移除" })).toBeEnabled();
  });

  it("shows maker, official name and media type read-only and the facts as editable fields", async () => {
    vi.spyOn(API, "getProviderModel").mockResolvedValue(veoDetail());
    renderSheet();

    const info = await infoSection();
    expect(within(info).getByText("veo-3")).toBeInTheDocument();
    expect(within(info).getByText("信息由官方维护，随官方数据更新。")).toBeInTheDocument();
    expect(within(info).getByLabelText("显示名称")).toHaveValue("Veo 3");
    expect(within(info).getByRole("textbox", { name: "「可选时长」的值" })).toHaveValue("4, 6, 8");
    expect(within(info).queryByRole("button", { name: "恢复官方数据" })).not.toBeInTheDocument();
  });

  it("saves an edit of an official entry, then restores official data after confirming", async () => {
    const user = userEvent.setup();
    const shared = [{ provider_id: "gemini-vertex", display_name: "Vertex AI" }];
    const official = veoDetail({ shared_with: shared });
    const modified = veoDetail({
      display_name: "My Veo",
      source: "modified",
      official: { display_name: "Veo 3", facts: official.entry!.facts, price: null },
      shared_with: shared,
    });
    const get = vi.spyOn(API, "getProviderModel").mockResolvedValueOnce(official).mockResolvedValueOnce(official);
    const update = vi.spyOn(API, "updateProviderModel").mockResolvedValue(modified);
    const restore = vi.spyOn(API, "restoreCatalogEntry").mockResolvedValue();
    const { onSaved } = renderSheet();

    const info = await infoSection();
    expect(within(info).getByText("「Vertex AI」也使用这些信息，修改会一起生效。")).toBeInTheDocument();
    await user.clear(within(info).getByLabelText("显示名称"));
    await user.type(within(info).getByLabelText("显示名称"), "My Veo");
    expect(screen.getByText(/保存后，这个模型改用你修改的信息，不再随官方更新。/)).toHaveTextContent(
      "「Vertex AI」也会一起改变。",
    );

    await user.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() =>
      expect(update).toHaveBeenCalledWith("custom-3", "relay-video", {
        entry: { maker: "google", name: "veo-3", media_type: "video", display_name: "My Veo" },
      }),
    );
    expect(await within(info).findByText("你修改过这些信息，官方更新不会覆盖。")).toBeInTheDocument();
    expect(screen.queryByText(/不再随官方更新。/)).not.toBeInTheDocument();
    expect(within(info).getByText("Veo 3", { selector: "span" })).toBeInTheDocument();

    await user.click(within(info).getByRole("button", { name: "恢复官方数据" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("你对「My Veo」所做的修改会被丢弃，无法撤销。「Vertex AI」也会一起恢复。");
    expect(restore).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: "恢复官方数据" }));

    await waitFor(() =>
      expect(restore).toHaveBeenCalledWith({ maker: "google", name: "veo-3", media_type: "video" }),
    );
    await waitFor(() => expect(within(info).getByLabelText("显示名称")).toHaveValue("Veo 3"));
    expect(within(info).getByText("信息由官方维护，随官方数据更新。")).toBeInTheDocument();
    expect(get).toHaveBeenCalledTimes(2);
    expect(onSaved).toHaveBeenLastCalledWith(official.model, "relay-video");
    expect(update).toHaveBeenCalledTimes(1);
  });

  it("edits the price table in the model info, blocks saving while a tier has no price, and saves the whole table", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "getProviderModel").mockResolvedValue(veoDetail());
    const update = vi.spyOn(API, "updateProviderModel").mockResolvedValue(veoDetail());
    renderSheet();

    const info = await infoSection();
    expect(within(info).getByText("不填价格时，调用费用记为未定价。")).toBeInTheDocument();
    await user.click(within(info).getByRole("button", { name: "人民币" }));
    await user.click(within(info).getByRole("button", { name: "添加计费项" }));
    await user.click(await screen.findByRole("menuitem", { name: "视频时长" }));

    expect(within(info).getByText("请填写单价。")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "保存" }));
    expect(await screen.findByText(/「模型信息」里有填写不正确的值。/)).toBeInTheDocument();
    expect(update).not.toHaveBeenCalled();

    await user.type(within(info).getByRole("textbox", { name: "视频时长的单价" }), "0.5");
    await user.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() =>
      expect(update).toHaveBeenCalledWith("custom-3", "relay-video", {
        entry: {
          maker: "google",
          name: "veo-3",
          media_type: "video",
          price: { currency: "CNY", meters: [{ meter: "output_seconds", dims: [], rows: [{ when: {}, price: 0.5 }] }] },
        },
      }),
    );
  });

  it("clears the price table when every billing item is deleted", async () => {
    const user = userEvent.setup();
    const price = { currency: "USD", meters: [{ meter: "output_seconds", dims: [], rows: [{ when: {}, price: 0.5 }] }] };
    vi.spyOn(API, "getProviderModel").mockResolvedValue(veoDetail({ price }));
    const update = vi.spyOn(API, "updateProviderModel").mockResolvedValue(veoDetail());
    renderSheet();

    const info = await infoSection();
    expect(within(info).getByRole("textbox", { name: "视频时长的单价" })).toHaveValue("0.5");
    await user.click(within(info).getByRole("button", { name: "删除计费项「视频时长」" }));
    await user.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() =>
      expect(update).toHaveBeenCalledWith("custom-3", "relay-video", {
        entry: { maker: "google", name: "veo-3", media_type: "video", price: null },
      }),
    );
  });

  it("shows the official value under a modified field and adopts it", async () => {
    const user = userEvent.setup();
    const base = veoDetail();
    vi.spyOn(API, "getProviderModel").mockResolvedValue(
      veoDetail({
        source: "modified",
        facts: { ...base.entry!.facts, durations: [5, 10] },
        official: { display_name: "Veo 3", facts: base.entry!.facts, price: null },
      }),
    );
    const update = vi.spyOn(API, "updateProviderModel").mockResolvedValue(base);
    renderSheet();

    const info = await infoSection();
    const durations = within(info).getByRole("textbox", { name: "「可选时长」的值" });
    expect(durations).toHaveValue("5, 10");
    expect(within(info).getByText("4, 6, 8 秒")).toBeInTheDocument();

    await user.click(within(info).getByRole("button", { name: "采用「可选时长」的官方值" }));

    expect(within(info).getByRole("textbox", { name: "「可选时长」的值" })).toHaveValue("4, 6, 8");
    expect(within(info).queryByText("4, 6, 8 秒")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() =>
      expect(update).toHaveBeenCalledWith("custom-3", "relay-video", {
        entry: { maker: "google", name: "veo-3", media_type: "video", facts: { durations: [4, 6, 8] } },
      }),
    );
  });

  describe("linking another model and filling in model information", () => {
    const VEO_HIT = { maker: "google", name: "veo-3", media_type: "video" as const, display_name: "Veo 3", discontinued: false };

    beforeEach(() => {
      vi.spyOn(API, "searchCatalogEntries").mockResolvedValue({
        entries: [
          VEO_HIT,
          { maker: "openai", name: "gpt-5.5", media_type: "text", display_name: "GPT-5.5", discontinued: false },
        ],
      });
      vi.spyOn(API, "getNewEntryHints").mockResolvedValue({ existing: null, durations: [5, 10] });
    });

    it("links to a catalog entry: only the draft changes until saved", async () => {
      const user = userEvent.setup();
      vi.spyOn(API, "getProviderModel").mockResolvedValue(unmatchedVideo());
      const update = vi
        .spyOn(API, "updateProviderModel")
        .mockResolvedValue({ ...veoDetail(), entry_binding: "google/veo-3" });
      renderSheet();

      const info = await infoSection();
      await user.click(within(info).getByRole("button", { name: "从模型目录选择" }));
      await user.click(await screen.findByRole("option", { name: /Veo 3/ }));

      expect(within(info).getByText("保存后，这个模型的能力和价格按「Veo 3」取得。")).toBeInTheDocument();
      expect(update).not.toHaveBeenCalled();

      await user.click(screen.getByRole("button", { name: "保存" }));

      await waitFor(() =>
        expect(update).toHaveBeenCalledWith("custom-3", "relay-video", { entry_binding: "google/veo-3" }),
      );
      expect(await within(info).findByText("已关联到「Veo 3」，不再按名字对应。")).toBeInTheDocument();
    });

    it("rejects an entry of another media type without touching the draft", async () => {
      const user = userEvent.setup();
      vi.spyOn(API, "getProviderModel").mockResolvedValue(veoDetail());
      renderSheet();

      const info = await infoSection();
      await user.click(within(info).getByRole("button", { name: "关联其他模型" }));
      await user.click(await screen.findByRole("option", { name: /GPT-5.5/ }));

      expect(await within(info).findByRole("alert")).toHaveTextContent("这个模型是视频类型，只能关联同类型的模型。");
      expect(screen.getByRole("button", { name: "保存" })).toBeDisabled();
    });

    it("discards a pending unlink, and unlinks a bound model with the save", async () => {
      const user = userEvent.setup();
      vi.spyOn(API, "getProviderModel").mockResolvedValue({ ...veoDetail(), entry_binding: "google/veo-3" });
      const update = vi.spyOn(API, "updateProviderModel").mockResolvedValue(unmatchedVideo());
      renderSheet();

      const info = await infoSection();
      await user.click(within(info).getByRole("button", { name: "解除关联" }));
      expect(within(info).getByText("保存后，这个模型不再关联其他模型，改回按名字对应。")).toBeInTheDocument();
      await user.click(within(info).getByRole("button", { name: "放弃" }));
      expect(screen.getByRole("button", { name: "保存" })).toBeDisabled();

      await user.click(within(info).getByRole("button", { name: "解除关联" }));
      await user.click(screen.getByRole("button", { name: "保存" }));

      await waitFor(() => expect(update).toHaveBeenCalledWith("custom-3", "relay-video", { entry_binding: null }));
    });

    it("fills in the model information by hand: durations are prefilled by name and the entry is written with the save", async () => {
      const user = userEvent.setup();
      vi.spyOn(API, "getProviderModel").mockResolvedValue(unmatchedVideo());
      const update = vi
        .spyOn(API, "updateProviderModel")
        .mockResolvedValue({ ...veoDetail({ source: "user_created" }), entry_binding: "acme/relay-video" });
      renderSheet();

      const info = await infoSection();
      await user.click(within(info).getByRole("button", { name: "手动填写" }));
      const dialog = await screen.findByRole("dialog", { name: "手动填写模型信息" });
      expect(within(dialog).getByLabelText("模型名称")).toHaveValue("relay-video");
      await waitFor(() => expect(within(dialog).getByRole("textbox", { name: "「可选时长」的值" })).toHaveValue("5, 10"));
      expect(within(dialog).getByText("不填价格时，调用费用记为未定价。")).toBeInTheDocument();
      expect(within(dialog).getByRole("button", { name: "确定" })).toBeDisabled();

      await user.type(within(dialog).getByLabelText("模型厂商"), "acme");
      await user.type(within(dialog).getByLabelText("显示名称"), "My Video");
      await user.click(within(dialog).getByRole("button", { name: "确定" }));

      expect(update).not.toHaveBeenCalled();
      expect(within(info).getByText(/保存后新增模型信息「My Video」/)).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "保存" }));

      await waitFor(() =>
        expect(update).toHaveBeenCalledWith("custom-3", "relay-video", {
          new_entry: {
            maker: "acme",
            name: "relay-video",
            media_type: "video",
            display_name: "My Video",
            facts: { durations: [5, 10], resolutions: [] },
          },
        }),
      );
    });

    it("blocks a name the catalog already has and offers to select it", async () => {
      const user = userEvent.setup();
      vi.spyOn(API, "getProviderModel").mockResolvedValue(unmatchedVideo());
      vi.spyOn(API, "getNewEntryHints").mockResolvedValue({ existing: VEO_HIT, durations: [5, 10] });
      const update = vi.spyOn(API, "updateProviderModel").mockResolvedValue(veoDetail());
      renderSheet();

      const info = await infoSection();
      await user.click(within(info).getByRole("button", { name: "手动填写" }));
      const dialog = await screen.findByRole("dialog", { name: "手动填写模型信息" });
      await user.type(within(dialog).getByLabelText("模型厂商"), "acme");

      expect(await within(dialog).findByText("模型目录中已有这个模型，请直接选择。")).toBeInTheDocument();
      expect(within(dialog).getByRole("button", { name: "确定" })).toBeDisabled();

      await user.click(within(dialog).getByRole("button", { name: "选择「Veo 3」" }));
      await user.click(screen.getByRole("button", { name: "保存" }));

      await waitFor(() =>
        expect(update).toHaveBeenCalledWith("custom-3", "relay-video", { entry_binding: "google/veo-3" }),
      );
    });

    it("leaves nothing behind when the manual form is cancelled", async () => {
      const user = userEvent.setup();
      vi.spyOn(API, "getProviderModel").mockResolvedValue(unmatchedVideo());
      const update = vi.spyOn(API, "updateProviderModel");
      const create = vi.spyOn(API, "createCatalogEntry");
      renderSheet();

      const info = await infoSection();
      await user.click(within(info).getByRole("button", { name: "手动填写" }));
      const dialog = await screen.findByRole("dialog", { name: "手动填写模型信息" });
      await user.type(within(dialog).getByLabelText("模型厂商"), "acme");
      await user.click(within(dialog).getByRole("button", { name: "取消" }));

      await waitFor(() => expect(screen.queryByRole("dialog", { name: "手动填写模型信息" })).not.toBeInTheDocument());
      expect(update).not.toHaveBeenCalled();
      expect(create).not.toHaveBeenCalled();
      expect(screen.getByRole("button", { name: "保存" })).toBeDisabled();
    });

    it("offers no linking for an official model", async () => {
      vi.spyOn(API, "getProviderModel").mockResolvedValue({ ...veoDetail(), model: item({ official: true, flags: [] }) });
      renderSheet({ providerId: "gemini-vertex", custom: undefined });

      const info = await infoSection();
      expect(within(info).queryByRole("button", { name: "关联其他模型" })).not.toBeInTheDocument();
    });

    it("offers to switch a user-created entry to the official data once the official data has it", async () => {
      const user = userEvent.setup();
      const base = veoDetail();
      vi.spyOn(API, "getProviderModel").mockResolvedValue(
        veoDetail({
          source: "user_created",
          display_name: "My Veo",
          official: { display_name: "Veo 3", facts: base.entry!.facts, price: null },
          shared_with: [{ provider_id: "gemini-vertex", display_name: "Vertex AI" }],
        }),
      );
      const restore = vi.spyOn(API, "restoreCatalogEntry").mockResolvedValue();
      renderSheet();

      const info = await infoSection();
      expect(
        within(info).getByText("官方数据现已收录这个模型。你填写的信息不会随官方更新，可以改用官方数据。"),
      ).toBeInTheDocument();
      await user.click(within(info).getByRole("button", { name: "改用官方数据" }));
      const dialog = await screen.findByRole("alertdialog");
      expect(dialog).toHaveTextContent("你为「My Veo」填写的信息会被官方数据替换，无法撤销。「Vertex AI」也会一起改用。");
      expect(restore).not.toHaveBeenCalled();
      await user.click(within(dialog).getByRole("button", { name: "改用官方数据" }));

      await waitFor(() => expect(restore).toHaveBeenCalledWith({ maker: "google", name: "veo-3", media_type: "video" }));
    });
  });

  describe("image input mode", () => {
    it("allows toggling image input mode on a supported official model and sends image_input_mode on save", async () => {
      const user = userEvent.setup();
      const detail = unmatchedVideo({
        model: item({ official: true, flags: [], media_type: "video", endpoint: "ark-seedance-2" }),
        endpoint: "ark-seedance-2",
        image_input_mode: "default",
        image_url_input_supported: true,
      });
      vi.spyOn(API, "getProviderModel").mockResolvedValue(detail);
      const update = vi
        .spyOn(API, "updateProviderModel")
        .mockResolvedValue({ ...detail, image_input_mode: "url" });
      renderSheet({ providerId: "ark", custom: undefined });

      const trigger = await screen.findByLabelText("图片传入方式");
      expect(trigger).toBeEnabled();
      await user.click(trigger);
      await user.click(await screen.findByRole("option", { name: "通过图片 URL 传入" }));
      await user.click(screen.getByRole("button", { name: "保存" }));

      await waitFor(() =>
        expect(update).toHaveBeenCalledWith("ark", "relay-video", { image_input_mode: "url" }),
      );
    });

    it("disables image input mode and shows unsupported hint when endpoint does not support URL input", async () => {
      vi.spyOn(API, "getProviderModel").mockResolvedValue(
        unmatchedVideo({
          model: item({ official: true, flags: [], media_type: "image", endpoint: "openai-images" }),
          endpoint: "openai-images",
          image_input_mode: "default",
          image_url_input_supported: false,
          capabilities: { media_type: "image", editable: [], displayed: [], base: {}, overrides: {}, effective: {} },
        }),
      );
      renderSheet({ providerId: "openai", custom: undefined });

      const trigger = await screen.findByLabelText("图片传入方式");
      expect(trigger).toBeDisabled();
      expect(screen.getByText("当前调用端点不支持外部图片 URL，无法切换。")).toBeInTheDocument();
    });

    it("omits image input mode control for text models", async () => {
      vi.spyOn(API, "getProviderModel").mockResolvedValue(
        unmatchedVideo({
          model: item({ official: true, flags: [], media_type: "text", endpoint: "openai-chat" }),
          endpoint: "openai-chat",
          image_input_mode: "default",
          image_url_input_supported: false,
          capabilities: { media_type: "text", editable: [], displayed: [], base: {}, overrides: {}, effective: {} },
        }),
      );
      renderSheet({ providerId: "openai", custom: undefined });

      await screen.findByRole("dialog");
      expect(screen.queryByLabelText("图片传入方式")).not.toBeInTheDocument();
    });
  });
});

function veoDetail(entry: Partial<NonNullable<ProviderModelDetail["entry"]>> = {}): ProviderModelDetail {
  return unmatchedVideo({
    model: item({ display_name: entry.display_name ?? "Veo 3", flags: [] }),
    entry: {
      maker: "google",
      name: "veo-3",
      display_name: "Veo 3",
      media_type: "video",
      aliases: [],
      discontinued: false,
      context_length: null,
      facts: {
        durations: [4, 6, 8],
        resolutions: ["720p", "1080p"],
        duration_constraints: { by_resolution: {}, with_reference_images: [] },
      },
      price: null,
      source: "official",
      official: null,
      shared_with: [],
      ...entry,
    },
  });
}

async function infoSection() {
  return (await screen.findByRole("heading", { name: "模型信息" })).closest("section")!;
}
