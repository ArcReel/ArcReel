import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { API, ApiRequestError } from "@/api";
import { NO_CHANGES, PartialSaveError, SavedWithoutRefresh, useEditUnit, type EditUnit } from "@/components/shared/edit-unit/useEditUnit";
import { isValidEpisodeTargetDuration } from "./model/episode-target-duration";
import { executingImageModel, executingVideoModel } from "@/components/shared/model-config/model-layers";
import { countModelOverrides } from "./model/model-overrides";
import { ProjectModelsCard, type ModelConfigValue } from "./ProjectModelsCard";
import { narrationDeliveryProblem } from "@/components/shared/model-config/narration-delivery";
import { isValidSpeechRate } from "./model/speech-rate";
import { LoadingState } from "@/components/shared/LoadingState";
import { useModelCapabilities } from "@/hooks/useModelCapabilities";
import { useEndpointCatalogStore } from "@/stores/endpoint-catalog-store";
import { useDisplayNames } from "@/hooks/useDisplayNames";
import { useModelCandidates } from "@/hooks/useModelCandidates";
import { useAppStore } from "@/stores/app-store";
import type { CustomProviderInfo, NarrationDefaultsResponse, ProjectData, ProviderInfo } from "@/types";
import { errMsg, fallbackOnNonAbort } from "@/utils/async";
import { isoTimestampMicros } from "@/utils/date-format";
import { normalizeRoute } from "@/utils/generation-mode";
import { styleUploadFailureReason } from "@/utils/projects/style-upload-error";
import { getCustomProviderModels, getProviderModels } from "@/utils/providers/provider-models";

import { ProjectBasicsCard } from "./ProjectBasicsCard";
import {
  buildProjectPatch,
  deriveForm,
  formEqual,
  keepSavedStylePreview,
  mergeSettingsEdits,
  pendingStyleUpload,
  reconcileStory,
  storedImageQuality,
  STORY_FIELDS,
  storyEdit,
  storySetting,
  styleImageUrl,
  tabDirty,
  type FormTab,
  type GlobalModelDefaults,
  type ProjectFacts,
  type ProjectSettingsForm,
} from "./model/project-settings-form";
import { TabHeader } from "./SettingsBlock";
import { ProjectStyleCard } from "./ProjectStyleCard";
import { ProjectVoiceCard } from "./ProjectVoiceCard";

/** 项目设置表单需要的实例级配置：全局默认模型、可选供应商与配音默认值。与具体项目无关。 */
export interface ProjectSettingsContext {
  globals: GlobalModelDefaults;
  globalGenerateAudio: boolean;
  options: {
    videoBackends: string[];
    imageBackends: string[];
    textBackends: string[];
    audioBackends: string[];
    providerNames?: Record<string, string>;
    modelNames?: Record<string, string>;
  };
  providers: ProviderInfo[];
  customProviders: CustomProviderInfo[];
  narrationDefaults: NarrationDefaultsResponse | null;
}

export type ProjectSettingsFacts = ProjectFacts & { sourceLanguage: string | null };

export async function loadProjectSettingsContext(signal: AbortSignal): Promise<ProjectSettingsContext> {
  const [configRes, providers, customProviders, narrationDefaults, auto] = await Promise.all([
    API.getSystemConfig({ signal }),
    getProviderModels({ signal }).catch(fallbackOnNonAbort("project-settings:provider-models", [] as ProviderInfo[], signal)),
    getCustomProviderModels({ signal }).catch(fallbackOnNonAbort("project-settings:custom-provider-models", [] as CustomProviderInfo[], signal)),
    API.getNarrationDefaults({ signal }).catch(fallbackOnNonAbort("project-settings:narration-defaults", null, signal)),
    API.getAutoBackends({ signal }).catch(fallbackOnNonAbort("project-settings:auto-backends", null, signal)),
  ]);
  if (customProviders.length > 0 && !signal.aborted) await useEndpointCatalogStore.getState().fetch();
  const settings = configRes.settings;
  return {
    globals: {
      video: settings?.default_video_backend ?? "",
      videoI2V: settings?.default_video_backend_i2v ?? "",
      videoR2V: settings?.default_video_backend_r2v ?? "",
      image: settings?.default_image_backend ?? "",
      imageT2I: settings?.default_image_backend_t2i ?? "",
      imageI2I: settings?.default_image_backend_i2i ?? "",
      textDefault: settings?.default_text_backend ?? "",
      textSimple: settings?.text_backend_simple ?? "",
      textComplex: settings?.text_backend_complex ?? "",
      textReasoningSimple: settings?.text_reasoning_effort_simple ?? "",
      textReasoningComplex: settings?.text_reasoning_effort_complex ?? "",
      auto,
    },
    globalGenerateAudio: settings?.video_generate_audio ?? true,
    options: {
      videoBackends: configRes.options?.video_backends ?? [],
      imageBackends: configRes.options?.image_backends ?? [],
      textBackends: configRes.options?.text_backends ?? [],
      audioBackends: configRes.options?.audio_backends ?? [],
      providerNames: configRes.options?.provider_names,
      modelNames: configRes.options?.model_names,
    },
    providers,
    customProviders,
    narrationDefaults,
  };
}

export function projectSettingsFacts(projectData: ProjectData): ProjectSettingsFacts {
  const project = projectData as unknown as Record<string, unknown>;
  return {
    contentMode: typeof project.content_mode === "string" ? project.content_mode : "narration",
    generationRoute: normalizeRoute(project.generation_mode),
    sourceLanguage: typeof project.source_language === "string" ? project.source_language : null,
  };
}

function newerThan(snapshot: ProjectSettingsForm, receipt: ProjectSettingsForm): boolean {
  return snapshot.updatedAt !== undefined && receipt.updatedAt !== undefined && snapshot.updatedAt > receipt.updatedAt;
}

function basicsInvalid(value: ProjectSettingsForm, facts: ProjectFacts): boolean {
  return (
    !isValidSpeechRate(value.speechRate) ||
    (facts.contentMode === "ad"
      ? value.adTargetDuration === null
      : !isValidEpisodeTargetDuration(value.episodeTargetDuration))
  );
}

interface EditorOptions {
  projectName: string;
  context: ProjectSettingsContext;
  facts: ProjectSettingsFacts;
  /** 当前读到的项目设置；外部改动后更新它，编辑单元据此提示或接上新内容。 */
  source: ProjectSettingsForm;
  allowNavigation: (to: string) => boolean;
  refresh: () => Promise<ProjectSettingsForm | null>;
}

export interface ProjectSettingsEditor {
  unit: EditUnit<ProjectSettingsForm>;
  dirty: (tab: FormTab) => boolean;
  overrides: number;
  render: (tab: FormTab) => ReactNode;
}

/** 项目设置四个表单分区（基础、风格、模型、配音）共用一个编辑单元，切换分区不丢输入。 */
export function useProjectSettingsEditor({
  projectName,
  context,
  facts,
  source,
  allowNavigation,
  refresh,
}: EditorOptions): ProjectSettingsEditor {
  const { t, i18n } = useTranslation("dashboard");
  const { globals } = context;

  const { candidates, error: candidatesError, retrying: candidatesRetrying, reload: reloadCandidates } =
    useModelCandidates();
  useEffect(() => {
    void reloadCandidates();
  }, [reloadCandidates]);
  const catalogNames = useMemo(
    () => ({ provider_names: context.options.providerNames, model_names: context.options.modelNames }),
    [context.options],
  );
  const { providerNames, modelNames } = useDisplayNames(
    context.providers,
    context.customProviders,
    catalogNames,
    candidates,
  );

  const persistProject = useCallback(
    async (
      value: ProjectSettingsForm,
      saved: ProjectSettingsForm,
      patch: ReturnType<typeof buildProjectPatch>,
      file: File | null,
    ): Promise<ProjectSettingsForm> => {
      const res = await API.updateProject(projectName, patch);
      useAppStore.getState().invalidateCapabilities();
      const next = keepSavedStylePreview(deriveForm(res.project, projectName, globals, null), saved);
      if (!file) return next;
      let uploaded;
      try {
        uploaded = await API.uploadStyleImage(projectName, file);
      } catch (error) {
        const detail = styleUploadFailureReason(error, i18n.t("errors:upload_failed"));
        const message = detail
          ? t("project_settings_style_upload_failed_with_reason", { message: detail })
          : t("project_settings_style_upload_failed");
        throw new PartialSaveError(message, {
          saved: next,
          value: { ...next, style: value.style },
          cause: error,
        });
      }
      const preview = styleImageUrl(projectName, uploaded.style_image, Date.now());
      return { ...next, style: { kind: "image", preview, description: uploaded.style_description, file: null } };
    },
    [projectName, globals, t, i18n],
  );

  const saveStory = useCallback(
    async (draft: ProjectSettingsForm, base: ProjectSettingsForm, storyOnly: boolean) => {
      let saved = base;
      let value = draft;
      const pending = draft.pendingStory;
      let external: ProjectSettingsForm | undefined;
      if (pending && "changes" in pending) {
        const observed = await refresh();
        if (!observed) throw new Error(t("common:write_refresh_failed"));
        external = observed;
        const { confirmed, pendingStory } = reconcileStory(base.story, pending, observed.story);
        saved = { ...base, story: { ...(confirmed ?? base.story) } };
        value = { ...draft, story: { ...draft.story }, pendingStory };
      }

      // 先按原值与已确认的提交识别续写，再接入另窗改过的其余字段。
      const edit = storyEdit(value, saved);
      if (!edit) return { saved: external ?? saved, external, refreshed: !!external };
      if (external) {
        for (const field of STORY_FIELDS) {
          if (edit.changes[field] !== undefined) continue;
          saved.story[field] = external.story[field];
          value.story[field] = external.story[field];
        }
      }
      try {
        const receipt = await API.updateOverview(projectName, edit.changes, edit.base);
        const next = { ...saved, story: storySetting(receipt.overview), updatedAt: isoTimestampMicros(receipt.updated_at) };
        return { saved: next, external, refreshed: false };
      } catch (error) {
        const status = error instanceof ApiRequestError ? error.status : undefined;
        const observed = await refresh();
        external = observed ?? external;
        if (status !== undefined && status < 500 && status !== 409) {
          if (saved === base) throw error;
          throw new PartialSaveError(errMsg(error), { saved, value, external, cause: error });
        }
        const attempt = { changes: edit.changes, rejected: status === 409 };
        const { confirmed, pendingStory } = reconcileStory(saved.story, attempt, observed?.story ?? null);
        if (confirmed && observed && storyOnly) return { saved: observed, external: observed, refreshed: true };
        throw new PartialSaveError(errMsg(error), {
          saved: confirmed ? { ...saved, story: confirmed } : saved,
          value: { ...value, story: confirmed ?? value.story, pendingStory },
          external,
          cause: error,
        });
      }
    },
    [projectName, refresh, t],
  );

  const save = useCallback(
    async (value: ProjectSettingsForm, base: ProjectSettingsForm, captureSource?: () => ProjectSettingsForm | undefined) => {
      if (basicsInvalid(value, facts)) {
        throw new Error(t("project_settings_invalid_fields", { tab: t("project_settings_tab_basics") }));
      }
      const patch = buildProjectPatch(value, base, facts, globals);
      const changesTts = "audio_backend" in patch || "narration_voice" in patch || "narration_speed" in patch;
      const narrationProblem = changesTts ? narrationDeliveryProblem(value.narration) : null;
      if (narrationProblem) {
        throw new Error(t(narrationProblem === "model" ? "project_tts_model_required" : "project_narration_voice_required"));
      }

      // 故事设定先按原值提交，成功后才交付画幅和文件。
      const file = pendingStyleUpload(value, base);
      const storyOnly = Object.keys(patch).length === 0 && !file;
      const story = await saveStory(value, base, storyOnly);
      const { saved } = story;
      // 工作台的补偿刷新排在已有读取之后。失败时也要核对这期间才交付的快照。
      // 故事回执只确认故事，项目回执确认整个表单。续写仍按实际提交的原值校验。
      const latest = (receipt: ProjectSettingsForm, scope: "story" | "project") => {
        const snapshot = captureSource?.() ?? story.external;
        if (!snapshot) return receipt;
        if (newerThan(snapshot, receipt)) return snapshot;
        return scope === "project" ? receipt : { ...snapshot, story: receipt.story, updatedAt: receipt.updatedAt };
      };
      if (storyOnly) {
        if (saved === base) return NO_CHANGES;
        return story.refreshed || (await refresh()) ? saved : new SavedWithoutRefresh(saved, latest(saved, "story"));
      }
      const remaining = { ...value, story: saved.story, pendingStory: undefined };
      let next: ProjectSettingsForm;
      try {
        next = await persistProject(remaining, saved, patch, file);
      } catch (error) {
        const observed = await refresh();
        if (error instanceof PartialSaveError) {
          if (observed) throw error;
          const partial = error as PartialSaveError<ProjectSettingsForm>;
          throw new PartialSaveError(partial.message, {
            saved: partial.saved, value: partial.value, external: latest(partial.saved, "project"), cause: partial,
          });
        }
        if (saved === base) throw error;
        throw new PartialSaveError(errMsg(error), {
          saved,
          value: remaining,
          external: observed ?? latest(saved, "story"),
          cause: error,
        });
      }
      return (await refresh()) ? next : new SavedWithoutRefresh(next, latest(next, "project"));
    },
    [facts, globals, saveStory, persistProject, refresh, t],
  );
  const unit = useEditUnit({
    source,
    save,
    isEqual: formEqual,
    // 另窗可能在本次写入后只把梗概改回原文，期间没有读到中间稿。
    isNewerSource: (incoming, seen, saved) =>
      (seen.updatedAt === undefined || newerThan(incoming, seen)) && newerThan(incoming, saved),
    allowNavigation,
    preserveDraftBase: true,
    mergeEdits: mergeSettingsEdits,
  });
  const { value, savedValue, setValue } = unit;

  const stylePreview = value.style.kind === "image" ? value.style.preview : null;
  useEffect(() => {
    if (!stylePreview?.startsWith("blob:")) return;
    return () => URL.revokeObjectURL(stylePreview);
  }, [stylePreview]);

  const usesReferenceImages = facts.generationRoute === "reference_video";
  const videoModel = executingVideoModel(value.models, globals, usesReferenceImages);
  const i2vModel = executingVideoModel(value.models, globals, false);
  const t2iModel = executingImageModel(value.models, globals, "t2i");
  const modelValue: ModelConfigValue = {
    ...value.models,
    videoResolution: value.models.modelResolutions[videoModel] ?? null,
    videoResolutions: value.models.modelResolutions,
    imageResolution: value.models.modelResolutions[t2iModel] ?? null,
    imageResolutions: value.models.modelResolutions,
  };

  // 编辑器跨分页保留能力结果，切回模型页时不再先画一版缺少时长控件的卡片。
  const capabilities = useModelCapabilities({
    projectName,
    enabled: !!videoModel || context.options.videoBackends.length > 0,
    videoBackend: videoModel,
    videoResolution: modelValue.videoResolution,
    usesReferenceImages,
  });
  const i2vCapabilities = useModelCapabilities({
    projectName,
    enabled: usesReferenceImages && !!i2vModel,
    videoBackend: i2vModel,
    videoResolution: value.models.modelResolutions[i2vModel] ?? null,
    usesReferenceImages: false,
  });
  // 直达模型页只在首次读取时等待，编辑中的重查保留控件和焦点。
  const [modelsReady, setModelsReady] = useState(false);
  if (!modelsReady && (candidates || candidatesError) && !capabilities.loading && !i2vCapabilities.loading) {
    setModelsReady(true);
  }

  const render = (tab: FormTab): ReactNode => {
    switch (tab) {
      case "basics":
        return <ProjectBasicsCard value={value} savedValue={savedValue} onChange={setValue} facts={facts} />;
      case "style":
        return <ProjectStyleCard value={value.style} onChange={(style) => setValue((prev) => ({ ...prev, style }))} />;
      case "voice":
        return (
          <ProjectVoiceCard
            value={value}
            onChange={setValue}
            generationRoute={facts.generationRoute}
            narrationDefaults={context.narrationDefaults}
            audioBackends={context.options.audioBackends}
            providerNames={providerNames}
            modelNames={modelNames}
            lifecycle={candidates?.lifecycle}
          />
        );
      case "models":
        if (!modelsReady) return <LoadingState variant="pane" />;
        return (
          <div className="flex flex-col gap-3">
            <TabHeader title={t("project_settings_tab_models")} />
            <ProjectModelsCard
              capabilities={capabilities}
              i2vError={i2vCapabilities.videoModelError}
              value={modelValue}
              onChange={({
                videoResolution: _videoResolution,
                videoResolutions,
                imageResolution: _imageResolution,
                imageResolutions,
                ...next
              }) => {
                const nextT2iModel = executingImageModel(next, globals, "t2i");
                const nextResolutions =
                  videoResolutions !== modelValue.videoResolutions
                    ? videoResolutions
                    : imageResolutions !== modelValue.imageResolutions
                      ? imageResolutions
                      : value.models.modelResolutions;
                setValue((prev) => ({
                  ...prev,
                  models: {
                    ...prev.models,
                    ...next,
                    imageQuality: nextT2iModel === t2iModel ? next.imageQuality : storedImageQuality(prev.modelSettings, nextT2iModel),
                    modelResolutions: nextResolutions ?? prev.models.modelResolutions,
                  },
                }));
              }}
              providers={context.providers}
              customProviders={context.customProviders}
              options={{
                videoBackends: context.options.videoBackends,
                imageBackends: context.options.imageBackends,
                textBackends: context.options.textBackends,
                providerNames,
                modelNames,
              }}
              candidates={candidates}
              candidatesError={
                candidatesError ? { onRetry: () => void reloadCandidates(), retrying: candidatesRetrying } : undefined
              }
              globalDefaults={globals}
              videoGenerateAudio={value.models.generateAudio}
              globalVideoGenerateAudio={context.globalGenerateAudio}
              onVideoGenerateAudioChange={(generateAudio) =>
                setValue((prev) => ({ ...prev, models: { ...prev.models, generateAudio } }))
              }
              usesReferenceImages={usesReferenceImages}
              showDuration={facts.contentMode !== "ad"}
            />
          </div>
        );
    }
  };

  return {
    unit,
    dirty: (tab) => tabDirty(tab, value, savedValue),
    overrides: countModelOverrides(value.models, value.models.generateAudio),
    render,
  };
}
