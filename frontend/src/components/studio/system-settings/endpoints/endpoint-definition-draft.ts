import type {
  AnyEndpointDefinition,
  ComfyuiEndpointDefinition,
  EndpointDefinition,
  EndpointExtractSpec,
  EndpointInputEncoding,
  EndpointInputSource,
  EndpointPathItem,
  EndpointStandardStatus,
} from "@/types";


export type EndpointMediaType = "image" | "video";

export function definitionMediaType(definition: EndpointDefinition): EndpointMediaType {
  return definition.media_type ?? "video";
}

export type EndpointArtifactKey = "video_url" | "image_url" | "image_b64";

export interface MediaTypeFormProfile {
  inputSources: [EndpointInputSource, ...EndpointInputSource[]];
  artifactKeys: EndpointArtifactKey[];
  generationVariables: { name: string; descKey: string }[];
}

const variable = (name: string, descKey = `ce_var_${name}`) => ({ name, descKey });

export const MEDIA_TYPE_FORM_PROFILES: Record<EndpointMediaType, MediaTypeFormProfile> = {
  video: {
    inputSources: ["start_image", "end_image", "reference_images", "reference_audio_files"],
    artifactKeys: ["video_url"],
    generationVariables: [
      variable("prompt"),
      variable("model"),
      variable("duration"),
      variable("resolution"),
      variable("aspect_ratio"),
      variable("width"),
      variable("height"),
      variable("generate_audio"),
    ],
  },
  image: {
    inputSources: ["reference_images"],
    artifactKeys: ["image_url", "image_b64"],
    generationVariables: [
      variable("prompt"),
      variable("model"),
      variable("resolution", "ce_var_resolution_image"),
      variable("aspect_ratio"),
      variable("width"),
      variable("height"),
      variable("seed"),
    ],
  },
};

export const INPUT_ENCODINGS: EndpointInputEncoding[] = ["data_uri", "base64", "url"];

export function inputEncodingsForSource(source: EndpointInputSource): EndpointInputEncoding[] {
  return source === "reference_audio_files" ? ["data_uri", "base64"] : INPUT_ENCODINGS;
}

export const STANDARD_STATUSES: EndpointStandardStatus[] = [
  "queued",
  "running",
  "succeeded",
  "failed",
];

export const HTTP_METHODS = ["GET", "POST", "PUT"];

export type EndpointFormSection =
  | "meta"
  | "auth"
  | "inputs"
  | "submit"
  | "poll"
  | "status"
  | "capabilities"
  | "test";

export function newEndpointDefinition(author: string): EndpointDefinition {
  return {
    kind: "declarative",
    schema_version: "1.3.0",
    meta: { name: "", author, version: "1.0.0" },
    auth: { headers: { Authorization: "Bearer {{ api_key }}" } },
    inputs: { first_frame: { source: "start_image", encoding: "data_uri" } },
    submit: {
      method: "POST",
      url: "{{ base_url }}/",
      body: {},
      extract: { task_id: [] },
    },
    poll: {
      method: "GET",
      url: "{{ base_url }}/",
      extract: { status: [], video_url: [] },
    },
    status_map: {
      queued: "queued",
      processing: "running",
      succeeded: "succeeded",
      failed: "failed",
    },
  };
}


export function readPaths(spec: EndpointExtractSpec | undefined): EndpointPathItem[] {
  if (spec === undefined) return [];
  if (Array.isArray(spec)) return spec;
  return spec.paths ?? [];
}

export function writePaths(
  spec: EndpointExtractSpec | undefined,
  paths: EndpointPathItem[],
): EndpointExtractSpec {
  if (spec !== undefined && !Array.isArray(spec)) {
    return spec.accept === undefined ? { paths } : { paths, accept: spec.accept };
  }
  return paths;
}

export function isPlainPath(item: EndpointPathItem): item is string {
  return typeof item === "string";
}

export function pathItemText(item: EndpointPathItem): string {
  return isPlainPath(item) ? item : item.path;
}


const SECTION_BY_ROOT: Record<string, EndpointFormSection> = {
  meta: "meta",
  auth: "auth",
  inputs: "inputs",
  submit: "submit",
  poll: "poll",
  result: "poll",
  status_map: "status",
  capabilities: "capabilities",
};

export function sectionOfIssuePath(path: string): EndpointFormSection | null {
  const root = path.replace(/^\$\.?/, "").split(/[.[]/, 1)[0];
  return SECTION_BY_ROOT[root] ?? null;
}


export function renameKey<T>(
  record: Record<string, T>,
  from: string,
  to: string,
  value: T,
): Record<string, T> {
  if (from !== to && Object.hasOwn(record, to)) return record;
  return Object.fromEntries(Object.entries(record).map(([key, item]) =>
    key === from ? [to, value] : [key, item],
  ));
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function isDeclarativeDefinition(value: AnyEndpointDefinition): value is EndpointDefinition {
  return value.kind === "declarative";
}

function isOptionalString(value: unknown) {
  return value === undefined || typeof value === "string";
}

function isRenderablePathSpec(spec: unknown): boolean {
  const paths = isRecord(spec) ? spec.paths : spec;
  return Array.isArray(paths) && paths.every((item) =>
    typeof item === "string" || (isRecord(item) && typeof item.path === "string"),
  );
}

function isRenderableRequest(value: unknown): boolean {
  if (!isRecord(value) || !isRecord(value.extract)) return false;
  if (!isOptionalString(value.url) || !isOptionalString(value.method)) return false;
  return Object.entries(value.extract).every(([key, spec]) =>
    key === "usage"
      ? isRecord(spec) && Object.values(spec).every(isRenderablePathSpec)
      : isRenderablePathSpec(spec),
  );
}

// 只检查表单会直接读取的结构，缺少的字段仍可在表单中填写。
export function isRenderableDefinition(value: unknown): value is EndpointDefinition {
  if (!isRecord(value) || !isRecord(value.meta)) return false;
  const { media_type, meta, inputs, auth, status_map } = value;
  return (
    (media_type === undefined || media_type === "image" || media_type === "video") &&
    [meta.name, meta.author, meta.version].every(isOptionalString) &&
    (inputs === undefined || (isRecord(inputs) && Object.values(inputs).every((spec) =>
      isRecord(spec) && isOptionalString(spec.source) && isOptionalString(spec.encoding),
    ))) &&
    (auth === undefined || (isRecord(auth) && (auth.headers === undefined ||
      (isRecord(auth.headers) && Object.values(auth.headers).every(isOptionalString))))) &&
    (status_map === undefined || (isRecord(status_map) && Object.values(status_map).every(isOptionalString))) &&
    isRenderableRequest(value.submit) &&
    isRenderableRequest(value.poll) &&
    (value.result === undefined || isRenderableRequest(value.result))
  );
}

export function isRenderableComfyuiDefinition(value: unknown): value is ComfyuiEndpointDefinition {
  return isRecord(value) && value.kind === "comfyui" && isRecord(value.meta) && isRecord(value.workflow);
}

export function slugFromName(name: string): string {
  return name
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+/, "")
    .slice(0, 64)
    .replace(/-+$/, "");
}

export function definitionFileName(definition: AnyEndpointDefinition, installationSlug?: string | null): string {
  if (installationSlug) return `${installationSlug}.json`;
  return `${slugFromName(definition.meta?.name ?? "") || "endpoint"}.json`;
}
