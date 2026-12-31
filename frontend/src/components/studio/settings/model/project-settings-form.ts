import { API } from "@/api";
import type { ProjectSettingsTab } from "@/app-routes";
import type { MergeEdits } from "@/components/shared/edit-unit/useEditUnit";
import { executingImageModel, executingVideoModel } from "@/components/shared/model-config/model-layers";
import type { ModelConfigValue } from "./model-overrides";
import type { NarrationDeliveryValue } from "@/components/shared/model-config/narration-delivery";
import type {
  AutoBackendsResponse,
  CharacterVoiceBinding,
  ModelSettingEntry,
  NarrationDelivery,
  ProjectData,
} from "@/types";
import { DEFAULT_CHARACTER_VOICE_BINDING } from "@/types";
import { isoTimestampMicros } from "@/utils/date-format";
import { normalizeRoute, type GenerationRoute } from "@/utils/generation-mode";

export interface GlobalModelDefaults {
  video: string;
  videoI2V: string;
  videoR2V: string;
  image: string;
  imageT2I: string;
  imageI2I: string;
  auto?: AutoBackendsResponse | null;
}

export type ProjectStyle =
  | { kind: "none" }
  | { kind: "template"; templateId: string }
  | {
      kind: "custom";
      preview: string | null;
      description: string;
      file: File | null;
    };

/** 故事设定：分集规划与写稿的上下文。 */
export const STORY_FIELDS = ["synopsis", "genre", "theme", "world_setting"] as const;
export type StoryField = (typeof STORY_FIELDS)[number];
export type StorySetting = Record<StoryField, string>;
type StoryAttempt = { changes: Partial<StorySetting>; rejected: boolean };

export interface ProjectSettingsForm {
  /** 项目快照的写入时间，仅用于核对回执顺序，不参与草稿比较。 */
  updatedAt?: number;
  aspectRatio: string;
  story: StorySetting;
  /** 回读失败时保留待核对的提交。已观察到冲突后只保留字段名，不能再认领后来的相同内容。 */
  pendingStory?: StoryAttempt | { conflicts: StoryField[] };
  speechRate: number | null;
  episodeTargetDuration: number | null;
  adTargetDuration: number | null;
  style: ProjectStyle;
  models: Omit<ModelConfigValue, "videoResolution" | "videoResolutions" | "imageResolution" | "imageResolutions" | "imageQuality"> & {
    modelResolutions: Record<string, string | null>;
    generateAudio: boolean | null;
  };
  narration: NarrationDeliveryValue;
  voiceBinding: CharacterVoiceBinding;
  modelSettings: Record<string, ModelSettingEntry>;
}

export const FORM_TAB_FIELDS = {
  basics: ["aspectRatio", "story", "pendingStory", "speechRate", "episodeTargetDuration", "adTargetDuration"],
  style: ["style"],
  models: ["models", "modelSettings"],
  voice: ["narration", "voiceBinding"],
} as const satisfies Partial<Record<ProjectSettingsTab, readonly (keyof ProjectSettingsForm)[]>>;

export type FormTab = keyof typeof FORM_TAB_FIELDS;

export function isFormTab(tab: ProjectSettingsTab): tab is FormTab {
  return tab in FORM_TAB_FIELDS;
}

function sameStyle(a: ProjectStyle, b: ProjectStyle): boolean {
  if (a.kind === "custom" && b.kind === "custom") {
    return a.preview === b.preview && a.file === b.file && a.description === b.description;
  }
  return JSON.stringify(a) === JSON.stringify(b);
}

function sameFields(a: ProjectSettingsForm, b: ProjectSettingsForm, fields: readonly (keyof ProjectSettingsForm)[]) {
  return fields.every((field) =>
    field === "style" ? sameStyle(a.style, b.style) : JSON.stringify(a[field]) === JSON.stringify(b[field]),
  );
}

const ALL_FIELDS = Object.keys({
  aspectRatio: 0,
  story: 0,
  pendingStory: 0,
  speechRate: 0,
  episodeTargetDuration: 0,
  adTargetDuration: 0,
  style: 0,
  models: 0,
  narration: 0,
  voiceBinding: 0,
  modelSettings: 0,
} satisfies Record<Exclude<keyof ProjectSettingsForm, "updatedAt">, 0>) as (keyof ProjectSettingsForm)[];

export function formEqual(a: ProjectSettingsForm, b: ProjectSettingsForm): boolean {
  return a === b || sameFields(a, b, ALL_FIELDS);
}

export function tabDirty(tab: FormTab, value: ProjectSettingsForm, saved: ProjectSettingsForm): boolean {
  return !sameFields(value, saved, FORM_TAB_FIELDS[tab]);
}

export function styleImageUrl(projectName: string, styleImage: string, version: number | string | null): string {
  return API.getFileUrl(projectName, styleImage, version);
}

export function keepSavedStylePreview(next: ProjectSettingsForm, saved: ProjectSettingsForm): ProjectSettingsForm {
  if (next.style.kind !== "custom" || saved.style.kind !== "custom" || saved.style.file) return next;
  if (!next.style.preview || !saved.style.preview) return next;
  const unversioned = (url: string) => url.split("?")[0];
  if (unversioned(next.style.preview) !== unversioned(saved.style.preview)) return next;
  return { ...next, style: { ...next.style, preview: saved.style.preview } };
}

function str(value: unknown): string {
  return typeof value === "string" ? value : "";
}

export function storedImageQuality(settings: Record<string, ModelSettingEntry>, model: string): string | null {
  const value = settings[model]?.quality;
  return typeof value === "string" ? value : null;
}

export function withImageQuality(settings: ProjectSettingsForm["modelSettings"], model: string, quality: string | null) {
  if (!model || storedImageQuality(settings, model) === quality) return settings;
  const next = { ...settings };
  const entry = { ...settingEntry(settings[model]) };
  if (quality) entry.quality = quality;
  else delete entry.quality;
  if (Object.keys(entry).length) next[model] = entry;
  else delete next[model];
  return next;
}

function finiteOrNull(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function settingEntry(value: unknown): ModelSettingEntry {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value : {};
}

export function storySetting(overview: unknown): StorySetting {
  const record = overview !== null && typeof overview === "object" ? (overview as Record<string, unknown>) : {};
  return Object.fromEntries(STORY_FIELDS.map((field) => [field, str(record[field])])) as StorySetting;
}

/** 本次改动的故事设定字段，以及编辑前读到的原值（服务端按原值核对是否已被别处修改）。 */
export function storyEdit(
  value: ProjectSettingsForm,
  saved: ProjectSettingsForm,
): { changes: Partial<StorySetting>; base: Partial<StorySetting> } | null {
  // 在途改回原值，回读时却已被另窗改写，仍需按原值校验，不能跳过它继续保存画幅。
  const pending = value.pendingStory;
  const changed = STORY_FIELDS.filter((field) =>
    (pending && "conflicts" in pending && pending.conflicts.includes(field)) ||
    (value.story[field] !== saved.story[field] && value.story[field].trim() !== saved.story[field]),
  );
  if (changed.length === 0) return null;
  return {
    changes: Object.fromEntries(changed.map((field) => [
      field, value.story[field] === saved.story[field] ? saved.story[field] : value.story[field].trim(),
    ])),
    base: Object.fromEntries(changed.map((field) => [field, saved.story[field]])),
  };
}

/** 一次写入的字段在同一份回读中全部吻合，才确认这一批。未提交字段仍按编辑前的原值校验。 */
export function reconcileStory(
  base: StorySetting,
  attempt: StoryAttempt,
  observed: StorySetting | null,
): { confirmed?: StorySetting; pendingStory?: ProjectSettingsForm["pendingStory"] } {
  if (!observed) return { pendingStory: attempt };
  const { changes, rejected } = attempt;
  const fields = STORY_FIELDS.filter((field) => changes[field] !== undefined);
  // 409 后即使另窗写了同样的内容，也只核对冲突字段，不把它当作自己的回执。
  if (!rejected && fields.every((field) => changes[field] === observed[field])) {
    return { confirmed: { ...base, ...changes } };
  }
  const conflicts = fields.filter((field) => observed[field] !== base[field]);
  return conflicts.length ? { pendingStory: { conflicts } } : {};
}

/** 回执中的其他窗口改动只接到未继续编辑的字段。续写以本次实际写入值或原先读到的值为准。 */
export const mergeSettingsEdits: MergeEdits<ProjectSettingsForm> = ({
  base, submitted, current, saved, value,
}) => {
  const draft = { ...value, story: { ...value.story } };
  for (const field of ALL_FIELDS) {
    if (field !== "story" && !sameFields(current, submitted, [field])) {
      Object.assign(draft, { [field]: current[field] });
    }
  }
  // 上传期间只改了文字时，采用已上传的图片，避免下次保存重复提交同一文件。
  if (
    submitted.style.kind === "custom" && submitted.style.file &&
    current.style.kind === "custom" && current.style.file === submitted.style.file &&
    value.style.kind === "custom" && !value.style.file
  ) {
    draft.style = { ...value.style, description: current.style.description };
  }
  // 失败时只有已确认的上一次提交可以推进原值。其余字段仍要接上回读，不能整份换回旧草稿。
  const confirmed = !value.pendingStory && sameFields(value, saved, ["story"]);
  const written = confirmed ? storyEdit(submitted, base)?.changes : undefined;
  const story = { ...saved.story };
  for (const field of STORY_FIELDS) {
    if (current.story[field] === submitted.story[field]) continue;
    draft.story[field] = current.story[field];
    if (current.story[field] === saved.story[field]) continue;
    if (confirmed) story[field] = written?.[field] ?? base.story[field];
    else if (submitted.story[field] === base.story[field]) story[field] = base.story[field];
  }
  return { saved: { ...saved, story }, value: draft };
};

export function deriveForm(
  projectData: ProjectData,
  projectName: string,
  globals: GlobalModelDefaults,
  fingerprints: Readonly<Record<string, number>> | null,
): ProjectSettingsForm {
  const project = projectData as unknown as Record<string, unknown>;
  const route = normalizeRoute(project.generation_mode);
  const models = {
    videoBackend: str(project.video_backend),
    videoProviderI2V: str(project.video_provider_i2v),
    videoProviderR2V: str(project.video_provider_r2v),
    imageBackendDefault: str(project.default_image_backend),
    imageBackendT2I: str(project.image_provider_t2i),
    imageBackendI2I: str(project.image_provider_i2i),
  };

  const executingVb = executingVideoModel(models, globals, route === "reference_video");
  const executingI2V = executingVideoModel(models, globals, false);
  const executingIb = executingImageModel(models, globals, "t2i");
  const executingI2I = executingImageModel(models, globals, "i2i");
  const modelSettings = (project.model_settings ?? {}) as Record<string, ModelSettingEntry>;
  const legacyVideo = (project.video_model_settings ?? {}) as Record<string, { resolution?: string | null }>;
  const modelResolutions: Record<string, string | null> = Object.fromEntries(
    Object.entries(modelSettings).map(([model, settings]) => [model, settingEntry(settings).resolution ?? null]),
  );
  for (const model of new Set([executingVb, executingI2V])) {
    if (!model) continue;
    const modelId = model.includes("/") ? model.split("/")[1] : model;
    modelResolutions[model] = modelResolutions[model] ?? legacyVideo[modelId]?.resolution ?? null;
  }
  for (const model of new Set([executingIb, executingI2I])) {
    if (!model) continue;
    modelResolutions[model] = modelResolutions[model] ?? null;
  }

  const rawTarget = project.target_duration;
  const styleImage = str(project.style_image);
  const templateId = str(project.style_template_id);
  const description = str(project.style_description);

  return {
    updatedAt: isoTimestampMicros(projectData.metadata?.updated_at),
    aspectRatio: str(project.aspect_ratio) || "9:16",
    story: storySetting(project.overview),
    speechRate: finiteOrNull(project.speech_rate_units_per_second),
    episodeTargetDuration: finiteOrNull(project.episode_target_duration),
    adTargetDuration: typeof rawTarget === "number" && Number.isInteger(rawTarget) && rawTarget > 0 ? rawTarget : null,
    style: styleImage || (!templateId && description)
      ? {
          kind: "custom",
          preview: styleImage ? styleImageUrl(projectName, styleImage, fingerprints?.[styleImage] ?? null) : null,
          description,
          file: null,
        }
      : templateId
        ? { kind: "template", templateId }
        : { kind: "none" },
    models: {
      ...models,
      defaultDuration: finiteOrNull(project.default_duration),
      modelResolutions,
      generateAudio: typeof project.video_generate_audio === "boolean" ? project.video_generate_audio : null,
    },
    narration: {
      override: Boolean(project.audio_backend),
      delivery: (project.narration_delivery === "use_tts" ? "use_tts" : "post_production") satisfies NarrationDelivery,
      audioBackend: str(project.audio_backend),
      narrationVoice: str(project.narration_voice),
      narrationDirection: str(project.narration_direction),
      narrationSpeed: finiteOrNull(project.narration_speed),
    },
    voiceBinding: project.character_voice_binding === "reference_audio" ? "reference_audio" : DEFAULT_CHARACTER_VOICE_BINDING,
    modelSettings,
  };
}

export interface ProjectFacts {
  contentMode: string;
  generationRoute: GenerationRoute;
}

type ProjectPatch = Partial<ProjectData> & { clear_style_image?: boolean };

function stylePatch(style: ProjectStyle, saved: ProjectStyle): ProjectPatch {
  if (sameStyle(style, saved)) return {};
  if (style.kind === "template") return { style_template_id: style.templateId };

  const previous = saved.kind === "custom" ? saved : null;
  const custom = style.kind === "custom" ? style : null;
  const description = custom?.description ?? "";
  const patch: ProjectPatch = {};
  if (description !== (previous?.description ?? "")) patch.style_description = description;
  if (previous?.preview && !custom?.preview) patch.clear_style_image = true;
  // 纯文本或更新描述时同步清空旧 style，避免不可见的遗留文本继续混入提示词。
  if (custom && "style_description" in patch) patch.style = "";
  // 仅上传图片时，等上传成功再由服务端撤掉模板。
  if (saved.kind === "template" && (!custom?.file || description)) patch.style_template_id = null;
  return patch;
}

function fullProjectPatch(
  value: ProjectSettingsForm,
  facts: ProjectFacts,
  globals: GlobalModelDefaults,
): ProjectPatch {
  const { models, narration } = value;

  const executingImage = executingImageModel(models, globals, "t2i");
  const modelSettings: Record<string, ModelSettingEntry> = { ...value.modelSettings };
  for (const [model, resolution] of Object.entries(models.modelResolutions)) {
    modelSettings[model] = { ...settingEntry(modelSettings[model]), resolution };
  }
  if (executingImage) {
    const { quality, ...rest } = settingEntry(modelSettings[executingImage]);
    modelSettings[executingImage] = {
      ...rest,
      resolution: models.modelResolutions[executingImage] ?? null,
      ...(quality ? { quality } : {}),
    };
  }

  return {
    video_backend: models.videoBackend || null,
    video_provider_i2v: models.videoProviderI2V || null,
    video_provider_r2v: models.videoProviderR2V || null,
    default_image_backend: models.imageBackendDefault || null,
    image_provider_t2i: models.imageBackendT2I || null,
    image_provider_i2i: models.imageBackendI2I || null,
    video_generate_audio: models.generateAudio,
    narration_delivery: narration.delivery,
    audio_backend: narration.audioBackend || null,
    narration_voice: narration.narrationVoice.trim() || null,
    narration_direction: narration.narrationDirection?.trim() || null,
    narration_speed: narration.narrationSpeed,
    character_voice_binding: value.voiceBinding,
    speech_rate_units_per_second: value.speechRate,
    aspect_ratio: value.aspectRatio || undefined,
    ...(facts.contentMode === "ad"
      ? value.adTargetDuration !== null
        ? { target_duration: value.adTargetDuration }
        : {}
      : { default_duration: models.defaultDuration, episode_target_duration: value.episodeTargetDuration }),
    model_settings: modelSettings,
  };
}

function sameModelSettings(a: Record<string, ModelSettingEntry>, b: Record<string, ModelSettingEntry>): boolean {
  const keys = Object.keys(a);
  return (
    keys.length === Object.keys(b).length &&
    keys.every(
      (key) =>
        key in b &&
        a[key].resolution === b[key].resolution &&
        (a[key].quality ?? null) === (b[key].quality ?? null),
    )
  );
}

export function buildProjectPatch(
  value: ProjectSettingsForm,
  saved: ProjectSettingsForm,
  facts: ProjectFacts,
  globals: GlobalModelDefaults,
): ProjectPatch {
  const next = fullProjectPatch(value, facts, globals);
  const base = fullProjectPatch(saved, facts, globals);
  const patch = stylePatch(value.style, saved.style);
  for (const key of Object.keys(next) as (keyof ProjectPatch)[]) {
    const same =
      key === "model_settings"
        ? sameModelSettings(next.model_settings ?? {}, base.model_settings ?? {})
        : next[key] === base[key];
    if (!same) Object.assign(patch, { [key]: next[key] });
  }
  if (value.narration.override && (value.narration.audioBackend !== saved.narration.audioBackend || !saved.narration.override)) {
    patch.audio_backend = value.narration.audioBackend;
    patch.narration_voice = value.narration.narrationVoice.trim();
    patch.narration_speed = value.narration.narrationSpeed;
    if (value.narration.narrationDirection?.trim()) patch.narration_direction = value.narration.narrationDirection.trim();
  } else if (!value.narration.override && saved.narration.override) {
    patch.audio_backend = null;
    delete patch.narration_voice;
    delete patch.narration_speed;
    delete patch.narration_direction;
  }
  return patch;
}

export function pendingStyleUpload(value: ProjectSettingsForm, saved: ProjectSettingsForm): File | null {
  return value.style.kind === "custom" && value.style.file && !sameStyle(value.style, saved.style)
    ? value.style.file
    : null;
}
