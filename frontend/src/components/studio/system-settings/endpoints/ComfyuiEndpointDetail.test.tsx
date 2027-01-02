import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "@/i18n";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import type {
  ComfyuiBindingCandidate,
  ComfyuiBindingTarget,
  ComfyuiEndpointDefinition,
  ComfyuiInferResponse,
  ComfyuiKeyInference,
  CustomEndpointInfo,
} from "@/types";
import {
  makeComfyuiCandidate,
  makeComfyuiDefinition,
  makeComfyuiInference,
} from "./comfyui-test-fixtures";
import { ComfyuiEndpointDetail, type ComfyuiEndpointDetailProps } from "./ComfyuiEndpointDetail";

const WORKFLOW: Record<string, unknown> = {
  "6": { class_type: "CLIPTextEncode", inputs: { text: "a cat" }, _meta: { title: "Positive" } },
  "7": { class_type: "CLIPTextEncode", inputs: { text: "blurry" }, _meta: { title: "Negative" } },
  "50": { class_type: "WanImageToVideo", inputs: { width: 832, height: 480, length: 81 } },
  "61": { class_type: "SaveVideo", inputs: { images: ["50", 0] } },
};

const PROMPT: ComfyuiBindingTarget = { node: "6", input: "text", class_type: "CLIPTextEncode", title: "Positive" };
const NEGATIVE: ComfyuiBindingTarget = { node: "7", input: "text", class_type: "CLIPTextEncode", title: "Negative" };
const OUTPUT: ComfyuiBindingTarget = { node: "61", class_type: "SaveVideo" };

const candidate = (target: ComfyuiBindingTarget, overrides?: Partial<ComfyuiBindingCandidate>) =>
  makeComfyuiCandidate(target, {
    score: 229,
    signals: [{ signal: "alias_only", weight: 32, message: "字段名与这项语义的常见写法一致" }],
    ...overrides,
  });

function picked(target: ComfyuiBindingTarget, overrides?: Partial<ComfyuiBindingCandidate>): ComfyuiKeyInference {
  return { state: "auto_selected", candidates: [candidate(target, { selected: true, ...overrides })], notes: [] };
}

const inference = (overrides?: Partial<ComfyuiInferResponse>) =>
  makeComfyuiInference({ savable: true, bindings: { prompt: picked(PROMPT), output: picked(OUTPUT) }, ...overrides });

const definition = (overrides?: Partial<ComfyuiEndpointDefinition>) => makeComfyuiDefinition(WORKFLOW, overrides);

function savedRecord(defn: ComfyuiEndpointDefinition): CustomEndpointInfo {
  return {
    installation: null,
    id: 8,
    key: "ce-8",
    display_name: defn.meta.name,
    kind: "comfyui",
    schema_version: "1.0.0",
    media_type: defn.media_type,
    definition: defn,
    created_at: null,
    updated_at: null,
  };
}

function renderDetail(
  options: {
    record?: CustomEndpointInfo | null;
    definition?: ComfyuiEndpointDefinition;
    inference?: ComfyuiInferResponse | null;
    fileName?: string | null;
    onSaved?: (record: CustomEndpointInfo) => void;
    onReimport?: (current: ComfyuiEndpointDefinition) => void;
    onDiscard?: () => void;
    onUpdateFromMarket?: ComfyuiEndpointDetailProps["onUpdateFromMarket"];
    marketUpdatePending?: boolean;
  } = {},
) {
  return render(
    <ComfyuiEndpointDetail
      record={options.record ?? null}
      definition={options.definition ?? definition()}
      sourceFileName={options.fileName ?? "wan22_i2v_api.json"}
      initialInference={options.inference === undefined ? inference() : options.inference}
      usages={[]}
      back={null}
      providers={[]}
      onSaved={options.onSaved ?? vi.fn()}
      onReimport={options.onReimport ?? vi.fn()}
      onDiscard={options.onDiscard ?? vi.fn()}
      onUpdateFromMarket={options.onUpdateFromMarket ?? vi.fn()}
      marketUpdatePending={options.marketUpdatePending ?? false}
      menuItems={() => null}
    />,
  );
}



function row(key: string): HTMLElement {
  const cell = screen.getByText(key, { selector: "span.font-mono" }).closest("div.grid");
  if (cell === null) throw new Error(`no row for ${key}`);
  return cell as HTMLElement;
}

describe("ComfyuiEndpointDetail", () => {
  beforeEach(() => {
    useAppStore.setState(useAppStore.getInitialState(), true);
    vi.restoreAllMocks();
  });

  it("selects multiple seconds inputs and resolves a frame conflict before saving", async () => {
    const duration = { node: "51", input: "duration", class_type: "Video" };
    const extra = { node: "52", input: "seconds", class_type: "Video" };
    const frames = { node: "50", input: "length", class_type: "WanImageToVideo" };
    const draft = definition({ workflow: {
      ...WORKFLOW,
      "51": { class_type: "Video", inputs: { duration: 5 } },
      "52": { class_type: "Video", inputs: { seconds: 5 } },
    } });
    const create = vi.spyOn(API, "createCustomEndpoint").mockResolvedValue(savedRecord(draft));
    renderDetail({ definition: draft, inference: inference({ bindings: {
      prompt: picked(PROMPT), output: picked(OUTPUT), frames: picked(frames),
      duration: { state: "unbound", candidates: [candidate(duration)], notes: [] },
    } }) });
    await userEvent.click(within(row("duration")).getByRole("button"));
    const checkbox = screen.getByRole("checkbox");
    await userEvent.click(checkbox);
    expect(screen.getByText(/时长（duration）和帧数（frames）不能同时绑定/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(create).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "渲染 /prompt 请求体" })).toBeDisabled();
    await userEvent.click(checkbox);
    expect(screen.getByRole("button", { name: "渲染 /prompt 请求体" })).toBeEnabled();
    await userEvent.click(checkbox);
    await userEvent.click(screen.getByRole("combobox", { name: "为 duration 手选落点" }));
    await userEvent.click(await screen.findByRole("option", { name: /#52 Video.seconds/ }));
    expect(within(row("duration")).getByText("2 个入口")).toBeInTheDocument();
    await userEvent.click(within(row("duration")).getByRole("button"));
    await userEvent.click(within(row("frames")).getByRole("button"));
    await userEvent.click(screen.getByRole("button", { name: "标为不支持" }));
    await userEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(create.mock.calls[0][0]).toMatchObject({ bindings: { duration: [duration, extra], frames: [] } });
  });

  it("requires an explicit choice after removing the last audio target inline", async () => {
    const audio = { node: "501", input: "audio", class_type: "LoadAudio" };
    const create = vi.spyOn(API, "createCustomEndpoint").mockResolvedValue(savedRecord(definition()));
    renderDetail({ inference: inference({ bindings: {
      prompt: picked(PROMPT), output: picked(OUTPUT),
      reference_audio: { state: "needs_confirmation", candidates: [candidate(audio)], notes: [] },
    } }) });
    await userEvent.click(screen.getByRole("checkbox"));
    await userEvent.click(screen.getByRole("button", { name: "移除" }));
    await userEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(create).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "标为不支持" }));
    await userEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(create.mock.calls[0][0]).toMatchObject({ bindings: { reference_audio: [] } });
  });

  const preview = {
    submit: { method: "POST", url: "/prompt", headers: {}, body: {} },
    poll: { method: "GET", url: "/history", headers: {}, body: null },
    result: null,
  };

  it("drops the uploaded file when a reference binding is removed and added back", async () => {
    const send = vi.spyOn(API, "previewEndpointRequest").mockResolvedValue({ ...preview, conversions: null });
    const image = { node: "401", input: "image", class_type: "LoadImage" };
    renderDetail({
      definition: definition({ workflow: { ...WORKFLOW, "401": { class_type: "LoadImage", inputs: { image: "" } } } }),
      inference: inference({ bindings: { prompt: picked(PROMPT), output: picked(OUTPUT), reference_images: picked(image) } }),
    });
    const file = new File(["test"], "image.png", { type: "image/png" });
    await userEvent.upload(screen.getByLabelText(/参考图/), file);
    const submit = screen.getByRole("button", { name: "渲染 /prompt 请求体" });
    await userEvent.click(submit);
    expect(send).toHaveBeenCalledWith(expect.anything(), { assets: { reference_images: [file] } });
    await userEvent.click(within(row("reference_images")).getByRole("button"));
    const binding = screen.getByRole("checkbox");
    await userEvent.click(binding);
    expect(screen.queryByLabelText(/参考图/)).not.toBeInTheDocument();
    await userEvent.click(binding);
    expect(screen.getByLabelText(/参考图/)).toBeVisible();
    await userEvent.click(submit);
    expect(send).toHaveBeenLastCalledWith(expect.objectContaining({ credentials: { base_url: "", api_key: "" } }), { assets: {} });
  });

  it("keeps the original video preview and resets resolution for the next image request", async () => {
    const send = vi.spyOn(API, "previewEndpointRequest").mockResolvedValue({
      ...preview,
      conversions: {
        workflow_sha256: "test", aspect_ratio: "9:16", resolution: "720p", duration_seconds: 5,
        width: 720, height: 1280, duration: null, frames: 120, seed: 123, negative_prompt: "", dropped_nodes: [],
      },
    });
    const pixels = { node: "50", class_type: "WanImageToVideo" };
    const seed = { node: "51", input: "seed", class_type: "KSampler" };
    const bindings = {
      prompt: picked(PROMPT), output: picked(OUTPUT),
      width: picked({ ...pixels, input: "width" }), height: picked({ ...pixels, input: "height" }),
    };
    vi.spyOn(API, "inferComfyuiBindings").mockResolvedValue(inference({
      media_type: "image", bindings: { ...bindings, seed: picked({ ...seed, policy: "keep" }) },
    }));
    renderDetail({
      definition: definition({ workflow: { ...WORKFLOW, "51": { class_type: "KSampler", inputs: { seed: 0 } } } }),
      inference: inference({ bindings: {
        ...bindings, frames: picked({ ...pixels, input: "length" }), seed: picked({ ...seed, policy: "random" }),
      } }),
    });
    await userEvent.click(screen.getByLabelText("分辨率"));
    await userEvent.click(await screen.findByRole("option", { name: "720p" }));
    const submit = screen.getByRole("button", { name: "渲染 /prompt 请求体" });
    await userEvent.click(submit);
    expect(send.mock.calls[0][0].parameters.resolution).toBe("720p");
    await userEvent.click(screen.getByRole("button", { name: "图片" }));
    expect(screen.getByText("120 帧")).toBeVisible();
    expect(screen.getByText("random")).toBeVisible();
    await userEvent.click(submit);
    expect(send.mock.calls[1][0]).toMatchObject({ definition: { media_type: "image" }, parameters: { resolution: null } });
  });

  it.each([
    { duration: 5, frames: null, label: "时长", written: "5 秒" },
    { duration: null, frames: 81, label: "帧数", written: "81 帧" },
    { duration: null, frames: null, label: "帧数", written: "未驱动这份 workflow，保留它自己的值" },
  ])("previews the requested seconds and the written value $written", async ({ duration, frames, label, written }) => {
    vi.spyOn(API, "previewEndpointRequest").mockResolvedValue({
      ...preview,
      conversions: {
        workflow_sha256: "abc", aspect_ratio: "16:9", resolution: null, width: null, height: null,
        duration_seconds: 5, duration, frames, seed: null, negative_prompt: "", dropped_nodes: [],
      },
    });
    renderDetail();
    await userEvent.click(screen.getByRole("button", { name: "渲染 /prompt 请求体" }));
    const term = await screen.findByText(label, { selector: "dt" });
    expect(term.nextElementSibling).toHaveTextContent("5 秒→" + written);
    expect(screen.queryByText(duration === null ? "时长" : "帧数", { selector: "dt" })).not.toBeInTheDocument();
  });

  it("keeps a new pick when retrying recognition of a single row", async () => {
    let release: (value: ComfyuiInferResponse) => void = () => {};
    const pending = new Promise<ComfyuiInferResponse>((resolve) => {
      release = resolve;
    });
    const infer = vi.spyOn(API, "inferComfyuiBindings").mockRejectedValueOnce(new Error("offline")).mockReturnValue(pending);
    renderDetail({
      inference: inference({
        bindings: {
          output: picked(OUTPUT),
          prompt: { state: "ambiguous", candidates: [candidate(PROMPT), candidate(NEGATIVE)], notes: [] },
        },
      }),
    });

    const group = screen.getByRole("radiogroup", { name: "候选落点" });
    await userEvent.click(within(group).getAllByRole("radio")[0]);
    await userEvent.click(screen.getAllByRole("button", { name: "重新识别" })[0]);
    await userEvent.click(await screen.findByRole("button", { name: "重试" }));
    await userEvent.click(within(group).getAllByRole("radio")[1]);
    release(inference({ bindings: { prompt: picked(PROMPT), output: picked(OUTPUT) } }));
    await act(async () => {
      await pending;
    });

    expect(within(row("prompt")).getByText("手动指定")).toBeInTheDocument();
    expect(within(row("prompt")).getByText(/#7/)).toBeInTheDocument();
    expect(infer.mock.calls[1][0]).toEqual(expect.objectContaining({ bindings: { output: [OUTPUT] } }));
  });

  it("saves a rematched prompt even when the old node still accepts text", async () => {
    const moved = { ...PROMPT, node: "8" };
    const stored = definition({
      workflow: {
        ...WORKFLOW,
        "6": { class_type: "CLIPTextEncode", inputs: { text: "other" }, _meta: { title: "Other" } },
        "8": WORKFLOW["6"],
      },
      bindings: { prompt: [PROMPT], output: [OUTPUT] },
    });
    vi.spyOn(API, "inferComfyuiBindings").mockResolvedValue(inference({ bindings: {
      prompt: picked(moved, { origin: "rematched" }), output: picked(OUTPUT, { origin: "kept" }),
    } }));
    const updated = { ...stored, bindings: { ...stored.bindings, prompt: [moved] } };
    const update = vi.spyOn(API, "updateCustomEndpoint").mockResolvedValue(savedRecord(updated));
    renderDetail({ record: savedRecord(stored), definition: stored, inference: null });

    await screen.findByText("prompt");
    expect(within(row("prompt")).getByText(/#8/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(update).toHaveBeenCalledWith(8, updated);
  });

  it("offers to save newly recognized consumers and can discard them back to the stored targets", async () => {
    const refs = ["401", "402"].map((node) => ({ node, input: "image", class_type: "LoadImage" }));
    const targets = refs.map((ref, index) => ({ ...ref, consumer: {
      node: "136", class_type: "MiniMaxH3ReferenceToVideo", input: `ref_images.ref_image_${index}`,
    } }));
    const stored = definition({
      workflow: {
        ...WORKFLOW,
        "401": { class_type: "LoadImage", inputs: { image: "" } },
        "402": { class_type: "LoadImage", inputs: { image: "" } },
        "136": { class_type: "MiniMaxH3ReferenceToVideo", inputs: {
          "ref_images.ref_image_0": ["401", 0], "ref_images.ref_image_1": ["402", 0],
        } },
      },
      bindings: { prompt: [PROMPT], output: [OUTPUT], reference_images: refs },
    });
    const infer = vi.spyOn(API, "inferComfyuiBindings").mockResolvedValue(inference({ bindings: {
      prompt: picked(PROMPT, { origin: "kept" }), output: picked(OUTPUT, { origin: "kept" }),
      reference_images: { state: "auto_selected", candidates: targets.map((t) => candidate(t, { selected: true, origin: "kept" })), notes: [] },
    } }));
    const updated = { ...stored, bindings: { ...stored.bindings, reference_images: targets } };
    const update = vi.spyOn(API, "updateCustomEndpoint").mockResolvedValue(savedRecord(updated));
    const onReimport = vi.fn();
    const open = () => renderDetail({ record: savedRecord(stored), definition: stored, inference: null, onReimport });
    const first = open();
    const save = () => screen.getByRole("button", { name: "保存" });
    await screen.findByText("reference_images");
    expect(save()).toBeEnabled();
    infer.mockRejectedValueOnce(new Error("offline"));
    await userEvent.click(screen.getByRole("button", { name: "放弃修改" }));
    const retry = await screen.findByRole("button", { name: "重试" });
    const name = screen.getByRole("textbox", { name: "端点名称" });
    await userEvent.type(name, " v2");
    expect(save()).toBeDisabled();
    await userEvent.click(retry);
    await screen.findByText("reference_images");
    expect(name).toHaveValue("Wan 2.2 i2v v2");
    expect(save()).toBeEnabled();
    await userEvent.clear(name);
    await userEvent.type(name, stored.meta.name);
    expect(screen.queryByRole("button", { name: "保存" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "重新导入" }));
    expect(onReimport).toHaveBeenCalledWith(stored);
    expect(update).not.toHaveBeenCalled();
    first.unmount();

    open();
    await screen.findByText("reference_images");
    await userEvent.click(save());
    expect(update).toHaveBeenCalledWith(8, updated);
    await waitFor(() => expect(screen.queryByRole("button", { name: "保存" })).not.toBeInTheDocument());
  });

  it("saves the definition with the confirmed bindings, then has nothing left to save", async () => {
    const created = savedRecord(definition({ bindings: { prompt: [PROMPT], output: [OUTPUT] } }));
    const create = vi.spyOn(API, "createCustomEndpoint").mockResolvedValue(created);
    const onSaved = vi.fn();
    renderDetail({ onSaved });

    await userEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(created));
    expect(create.mock.calls[0][0]).toMatchObject({ bindings: { prompt: [PROMPT], output: [OUTPUT] } });
    expect(screen.queryByRole("button", { name: "保存" })).not.toBeInTheDocument();
  });
});

it("saves ordered audio and explicit aspect values, and passes both to reimport", async () => {
  const audioA: ComfyuiBindingTarget = { node: "501", input: "audio", class_type: "LoadAudio" };
  const audioB: ComfyuiBindingTarget = { node: "502", input: "audio", class_type: "LoadAudio" };
  const aspect: ComfyuiBindingTarget = { node: "115", input: "aspect_ratio", class_type: "ResolutionSelector" };
  const draft = definition({ workflow: {
    ...WORKFLOW,
    "501": { class_type: "LoadAudio", inputs: { audio: "a.wav" } },
    "502": { class_type: "LoadAudio", inputs: { audio: "b.wav" } },
    "115": { class_type: "ResolutionSelector", inputs: { aspect_ratio: "16:9 (Widescreen)" } },
  } });
  const create = vi.spyOn(API, "createCustomEndpoint").mockResolvedValue(savedRecord(draft));
  const onReimport = vi.fn();
  renderDetail({ definition: draft, onReimport, inference: inference({ bindings: {
    prompt: picked(PROMPT), output: picked(OUTPUT),
    reference_audio: { state: "auto_selected", candidates: [candidate(audioA, { selected: true }), candidate(audioB, { selected: true })], notes: [] },
    aspect_ratio: picked(aspect),
  } }) });
  expect(screen.getByText("画幅绑定需要至少一个有效的对应值")).toBeInTheDocument();
  await userEvent.click(within(row("aspect_ratio")).getByRole("button"));
  await userEvent.type(screen.getByLabelText("16:9 对应值"), "16:9 (Widescreen)");
  await userEvent.type(screen.getByLabelText("9:16 对应值"), "9:16 (Portrait)");
  await userEvent.click(within(row("reference_audio")).getByRole("button"));
  await userEvent.click(screen.getAllByRole("button", { name: "上移" })[1]);
  await userEvent.click(screen.getByRole("button", { name: "保存" }));
  await waitFor(() => expect(create).toHaveBeenCalled());
  expect(create.mock.calls[0][0]).toMatchObject({ bindings: {
    reference_audio: [audioB, audioA],
    aspect_ratio: [{ ...aspect, values: { "16:9": "16:9 (Widescreen)", "9:16": "9:16 (Portrait)" } }],
  } });
  await userEvent.click(screen.getByRole("button", { name: "重新导入" }));
  expect(onReimport).toHaveBeenCalledWith(expect.objectContaining({ bindings: expect.objectContaining({
    reference_audio: [audioB, audioA],
    aspect_ratio: [{ ...aspect, values: { "16:9": "16:9 (Widescreen)", "9:16": "9:16 (Portrait)" } }],
  }) }));
});
