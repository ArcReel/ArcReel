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


describe("ProviderModelSheet", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useEndpointCatalogStore.setState(useEndpointCatalogStore.getInitialState(), true);
    vi.spyOn(API, "listEndpointCatalog").mockResolvedValue({ endpoints: [VIDEO_ENDPOINT] });
  });

  it("discards invalid edits to saved capabilities before saving other settings", async () => {
    const overrides = { durations: [5] };
    const detail = unmatchedVideo({
      capabilities: { ...unmatchedVideo().capabilities, overrides, effective: overrides },
    });
    vi.spyOn(API, "getProviderModel").mockResolvedValue(detail);
    const update = vi.spyOn(API, "updateProviderModel").mockResolvedValue(detail);
    renderSheet();
    await openAdvanced();
    const duration = () => screen.getByRole("textbox", { name: "「可选时长」的值" });
    const multiplier = () => screen.getByLabelText("倍率");
    fireEvent.change(multiplier(), { target: { value: "2" } });
    fireEvent.change(duration(), { target: { value: "bad" } });
    expect(duration()).toBeInvalid();
    fireEvent.click(screen.getByRole("button", { name: "放弃修改" }));
    expect(duration()).toHaveValue("5");
    expect(duration()).toBeValid();
    fireEvent.change(multiplier(), { target: { value: "3" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(update).toHaveBeenCalledWith("custom-3", "relay-video", { multiplier: 3 }));
  });

  it("keeps invalid duration input typed during a save until the user discards it", async () => {
    const detail = (seconds: number) => {
      const overrides = { durations: [seconds] };
      return unmatchedVideo({ capabilities: { ...unmatchedVideo().capabilities, overrides, effective: overrides } });
    };
    vi.spyOn(API, "getProviderModel").mockResolvedValue(detail(5));
    const write = createDeferred<ProviderModelDetail>();
    const update = vi.spyOn(API, "updateProviderModel").mockReturnValue(write.promise);
    renderSheet();
    await openAdvanced();
    const duration = () => screen.getByRole("textbox", { name: "「可选时长」的值" });
    fireEvent.change(duration(), { target: { value: "6" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    fireEvent.change(duration(), { target: { value: "bad" } });
    await act(async () => write.resolve(detail(6)));

    expect(duration()).toHaveValue("bad");
    expect(duration()).toBeInvalid();
    fireEvent.change(screen.getByLabelText("倍率"), { target: { value: "2" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(await screen.findByText(/「这个供应商支持的参数」里有填写不正确的值/)).toBeVisible();
    expect(update).toHaveBeenCalledExactlyOnceWith("custom-3", "relay-video", {
      capability_overrides: { durations: [6] },
    });
    fireEvent.click(screen.getByRole("button", { name: "放弃修改" }));
    expect(duration()).toHaveValue("6");
    expect(duration()).toBeValid();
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
    await openAdvanced();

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
    await openAdvanced();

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
    await openAdvanced();

    await user.click(await screen.findByRole("combobox", { name: "调用端点" }));
    await user.click(await screen.findByRole("option", { name: "MiniMax H3" }));
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(update).toHaveBeenCalledWith("minimax", "acme-video", { endpoint: "minimax-h3" }));
  });

  it("edits the price table in the model info, blocks saving while a tier has no price, and saves the whole table", async () => {
    const user = userEvent.setup();
    vi.spyOn(API, "getProviderModel").mockResolvedValue(veoDetail());
    const update = vi.spyOn(API, "updateProviderModel").mockResolvedValue(veoDetail());
    renderSheet();
    await openAdvanced();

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

    it("rejects an entry of another media type without touching the draft", async () => {
      const user = userEvent.setup();
      vi.spyOn(API, "getProviderModel").mockResolvedValue(veoDetail());
      renderSheet();
      await openAdvanced();

      const info = await infoSection();
      await user.click(within(info).getByRole("button", { name: "关联其他模型" }));
      await user.click(await screen.findByRole("option", { name: /GPT-5.5/ }));

      expect(await within(info).findByRole("alert")).toHaveTextContent("这个模型是视频类型，只能关联同类型的模型。");
      expect(screen.getByRole("button", { name: "保存" })).toBeDisabled();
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

async function openAdvanced() {
  fireEvent.click(await screen.findByRole("button", { name: /高级/ }));
}
