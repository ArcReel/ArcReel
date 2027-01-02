import type {
  ComfyuiBindingCandidate,
  ComfyuiBindingTarget,
  ComfyuiEndpointDefinition,
  ComfyuiInferResponse,
} from "@/types";

export function makeComfyuiCandidate(
  target: ComfyuiBindingTarget,
  overrides?: Partial<ComfyuiBindingCandidate>,
): ComfyuiBindingCandidate {
  return {
    target,
    score: 64,
    signals: [],
    selected: false,
    origin: "inferred",
    depth: null,
    ...overrides,
  };
}

export function makeComfyuiInference(overrides?: Partial<ComfyuiInferResponse>): ComfyuiInferResponse {
  return {
    media_type: "video",
    savable: false,
    bindings: {},
    notes: [],
    import_shape: "comfyui_api_workflow",
    wrapped_definition: null,
    ...overrides,
  };
}

export function makeComfyuiDefinition(
  workflow: Record<string, unknown>,
  overrides?: Partial<ComfyuiEndpointDefinition>,
): ComfyuiEndpointDefinition {
  return {
    kind: "comfyui",
    schema_version: "1.0.0",
    meta: { name: "Wan 2.2 i2v", author: "unknown", version: "1.0.0" },
    media_type: "video",
    workflow,
    bindings: {},
    ...overrides,
  };
}
