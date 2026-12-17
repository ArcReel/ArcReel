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

function candidate(
  target: ComfyuiBindingTarget,
  overrides?: Partial<ComfyuiBindingCandidate>,
): ComfyuiBindingCandidate {
  return {
    target,
    score: 229,
    signals: [{ signal: "alias_only", weight: 32, message: "字段名与这项语义的常见写法一致" }],
    selected: false,
    origin: "inferred",
    depth: null,
    ...overrides,
  };
}

function picked(target: ComfyuiBindingTarget, overrides?: Partial<ComfyuiBindingCandidate>): ComfyuiKeyInference {
  return { state: "auto_selected", candidates: [candidate(target, { selected: true, ...overrides })], notes: [] };
}

function inference(overrides?: Partial<ComfyuiInferResponse>): ComfyuiInferResponse {
  return {
    media_type: "video",
    savable: true,
    bindings: { prompt: picked(PROMPT), output: picked(OUTPUT) },
    notes: [],
    import_shape: "comfyui_api_workflow",
    wrapped_definition: null,
    ...overrides,
  };
}

function definition(overrides?: Partial<ComfyuiEndpointDefinition>): ComfyuiEndpointDefinition {
  return {
    kind: "comfyui",
    schema_version: "1.0.0",
    meta: { name: "Wan 2.2 i2v", author: "unknown", version: "1.0.0" },
    media_type: "video",
    workflow: WORKFLOW,
    bindings: {},
    ...overrides,
  };
}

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
