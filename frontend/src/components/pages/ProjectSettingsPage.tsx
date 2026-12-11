import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { useParams, useSearch } from "wouter";
import { useTranslation } from "react-i18next";
import { AlertCircle, Brain, Film, FolderTree, Loader2, Mic, Palette, Server, SlidersHorizontal, type LucideIcon } from "lucide-react";

import { API } from "@/api";
import { parseProjectSettingsTab, projectSettingsPath, type ProjectSettingsTab } from "@/app-routes";
import { Alert, AlertAction, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ProjectMemoryFiles } from "@/components/agent-memory/ProjectMemoryFiles";
import { McpServersSection } from "@/components/agent-settings/McpServersSection";
import { SaveBar } from "@/components/shared/edit-unit/SaveBar";
import { PartialSaveError, useEditUnit } from "@/components/shared/edit-unit/useEditUnit";
import { isValidEpisodeTargetDuration } from "@/components/shared/model-config/episode-target-duration";
import { executingImageModel, executingVideoModel } from "@/components/shared/model-config/model-layers";
import { countModelOverrides } from "@/components/shared/model-config/model-overrides";
import { ModelConfigSection, type ModelConfigValue } from "@/components/shared/model-config/ModelConfigSection";
import { narrationDeliveryProblem } from "@/components/shared/model-config/narration-delivery";
import { LazyBoundary } from "@/components/shared/LazyBoundary";
import { PageHeader } from "@/components/shared/page-shell/PageHeader";
import { PageShell, PageShellFooter, type ContainerTier } from "@/components/shared/page-shell/PageShell";
import { PageSidebar, type PageSidebarGroup } from "@/components/shared/page-shell/PageSidebar";
import { useProjectSettingsReturn } from "@/components/shared/page-shell/return-to";
import { isValidSpeechRate } from "@/components/shared/model-config/speech-rate";
import { useDisplayNames } from "@/hooks/useDisplayNames";
import { useModelCandidates } from "@/hooks/useModelCandidates";
import { useAppStore } from "@/stores/app-store";
import type { CustomProviderInfo, NarrationDefaultsResponse, ProviderInfo } from "@/types";
import { errMsg, fallbackOnNonAbort, voidCall } from "@/utils/async";
import { normalizeRoute } from "@/utils/generation-mode";
import { lazyNamed } from "@/utils/lazy-component";
import { styleUploadFailureReason } from "@/utils/projects/style-upload-error";
import { getProjectDisplayName } from "@/utils/projects/project-display";
import { getCustomProviderModels, getProviderModels } from "@/utils/providers/provider-models";

import { AgentProfileStatusRow } from "./project-settings/AgentProfileStatusRow";
import { BasicsTab } from "./project-settings/BasicsTab";
import {
  buildProjectPatch,
  deriveForm,
  formEqual,
  isFormTab,
  keepSavedStylePreview,
  pendingStyleUpload,
  storedImageQuality,
  styleImageUrl,
  tabDirty,
  type GlobalModelDefaults,
  type ProjectFacts,
  type ProjectSettingsForm,
} from "./project-settings/project-settings-form";
import { TabHeader } from "./project-settings/SettingsBlock";
import { StyleTab } from "./project-settings/StyleTab";
import { VoiceTab } from "./project-settings/VoiceTab";

const ProjectFilesView = lazyNamed(() => import("./project-settings/files/FileView"), "FileView");

const TABS: Record<ProjectSettingsTab, { labelKey: string; icon: LucideIcon }> = {
  basics: { labelKey: "project_settings_tab_basics", icon: SlidersHorizontal },
  style: { labelKey: "project_settings_tab_style", icon: Palette },
  models: { labelKey: "project_settings_tab_models", icon: Film },
  voice: { labelKey: "project_settings_tab_voice", icon: Mic },
  memory: { labelKey: "agent_memory_project_title", icon: Brain },
  mcp: { labelKey: "settings_mcp_servers", icon: Server },
  files: { labelKey: "project_settings_tab_files", icon: FolderTree },
};

const TAB_GROUPS: { id: string; labelKey?: string; tabs: ProjectSettingsTab[] }[] = [
  { id: "project", labelKey: "project_settings_group_project", tabs: ["basics", "style", "models", "voice"] },
  { id: "agent", labelKey: "project_settings_group_agent", tabs: ["memory", "mcp"] },
  { id: "files", tabs: ["files"] },
];

const parseTab = parseProjectSettingsTab;

interface LoadedSettings {
  source: ProjectSettingsForm;
  title: string;
  facts: ProjectFacts & { sourceLanguage: string | null };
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

async function loadSettings(projectName: string, signal: AbortSignal): Promise<LoadedSettings> {
  const [configRes, projectRes, providers, customProviders, narrationDefaults, auto] = await Promise.all([
    API.getSystemConfig({ signal }),
    API.getWorkspace(projectName, { signal }),
    getProviderModels({ signal }).catch(fallbackOnNonAbort("project-settings:provider-models", [] as ProviderInfo[], signal)),
    getCustomProviderModels({ signal }).catch(fallbackOnNonAbort("project-settings:custom-provider-models", [] as CustomProviderInfo[], signal)),
    API.getNarrationDefaults({ signal }).catch(fallbackOnNonAbort("project-settings:narration-defaults", null, signal)),
    API.getAutoBackends({ signal }).catch(fallbackOnNonAbort("project-settings:auto-backends", null, signal)),
  ]);
  const settings = configRes.settings;
  const globals: GlobalModelDefaults = {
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
  };
  const project = projectRes.project as unknown as Record<string, unknown>;
  return {
    source: deriveForm(projectRes.project, projectName, globals, projectRes.asset_fingerprints ?? null),
    title: typeof project.title === "string" ? project.title : "",
    facts: {
      contentMode: typeof project.content_mode === "string" ? project.content_mode : "narration",
      generationRoute: normalizeRoute(project.generation_mode),
      sourceLanguage: typeof project.source_language === "string" ? project.source_language : null,
    },
    globals,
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

export function ProjectSettingsPage() {
  const params = useParams<{ projectName: string }>();
  const projectName = params.projectName || "";
  return <ProjectSettingsView key={projectName} projectName={projectName} />;
}

function ProjectSettingsView({ projectName }: { projectName: string }) {
  const { t } = useTranslation("dashboard");
  const filesTab = parseTab(useSearch()) === "files";
  const [loaded, setLoaded] = useState<LoadedSettings | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadCount, setLoadCount] = useState(0);
  const [previousFilesTab, setPreviousFilesTab] = useState(filesTab);

  if (filesTab !== previousFilesTab) {
    setPreviousFilesTab(filesTab);
    if (!filesTab) {
      setLoaded(null);
      setLoadError(null);
    }
  }

  // react-doctor-disable-next-line react-doctor/no-set-state-after-await-in-effect -- await 后的写入都先检查 controller.signal.aborted，cleanup 中 abort 作废上一轮
  useEffect(() => {
    if (filesTab) return;
    const controller = new AbortController();
    voidCall(
      (async () => {
        try {
          const next = await loadSettings(projectName, controller.signal);
          if (controller.signal.aborted) return;
          setLoaded(next);
        } catch (error) {
          if (controller.signal.aborted) return;
          setLoadError(errMsg(error));
        }
      })(),
    );
    return () => controller.abort();
  }, [projectName, loadCount, filesTab]);

  if (filesTab) {
    return (
      <SettingsShell projectName={projectName} title={loaded ? projectTitle(loaded, t) : undefined} tier="bleed">
        <LazyBoundary variant="pane">
          <ProjectFilesView projectName={projectName} />
        </LazyBoundary>
      </SettingsShell>
    );
  }

  if (loaded) return <LoadedProjectSettings projectName={projectName} loaded={loaded} />;

  return (
    <SettingsShell projectName={projectName}>
      {loadError ? (
        <Alert variant="destructive">
          <AlertCircle aria-hidden />
          <AlertDescription>{t("project_settings_load_failed", { message: loadError })}</AlertDescription>
          <AlertAction>
            <Button
              variant="outline"
              size="xs"
              onClick={() => {
                setLoadError(null);
                setLoadCount((count) => count + 1);
              }}
            >
              {t("common:retry")}
            </Button>
          </AlertAction>
        </Alert>
      ) : (
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 aria-hidden className="size-4 animate-spin" />
          {t("common:loading")}
        </p>
      )}
    </SettingsShell>
  );
}

function projectTitle(loaded: LoadedSettings, t: (key: string) => string) {
  return getProjectDisplayName(loaded.title, t("untitled_project"));
}

function SettingsShell({
  projectName,
  title,
  badges,
  tier = "constrained",
  children,
}: {
  projectName: string;
  title?: string;
  badges?: Partial<Record<ProjectSettingsTab, ReactNode>>;
  tier?: ContainerTier;
  children: ReactNode;
}) {
  const { t } = useTranslation(["dashboard", "common"]);
  const goBack = useProjectSettingsReturn(projectName);
  const tab = parseTab(useSearch());

  const groups = useMemo<PageSidebarGroup[]>(
    () =>
      TAB_GROUPS.map((group) => ({
        id: group.id,
        label: group.labelKey ? t(group.labelKey) : undefined,
        items: group.tabs.map((id) => ({
          id,
          label: t(TABS[id].labelKey),
          icon: TABS[id].icon,
          href: projectSettingsPath(projectName, id),
          badge: badges?.[id],
        })),
      })),
    [t, projectName, badges],
  );

  return (
    <PageShell
      header={
        <PageHeader
          back={{
            label: t("common:back"),
            onClick: goBack,
          }}
          title={t("project_settings")}
          subtitle={title}
        />
      }
      sidebar={<PageSidebar label={t("project_settings")} groups={groups} activeId={tab} replace />}
      tier={tier}
    >
      {children}
    </PageShell>
  );
}

function TabBadge({ overrides, dirty }: { overrides?: number; dirty: boolean }) {
  const { t } = useTranslation("common");
  if (!overrides && !dirty) return undefined;
  return (
    <span className="flex shrink-0 items-center gap-1.5">
      {!!overrides && (
        <span className="text-xs text-muted-foreground tabular-nums">
          {t("dashboard:project_settings_overrides_badge", { count: overrides })}
        </span>
      )}
      {dirty && <span role="img" aria-label={t("unsaved_changes")} className="size-1.5 rounded-full bg-warn" />}
    </span>
  );
}

function basicsInvalid(value: ProjectSettingsForm, facts: ProjectFacts): boolean {
  return (
    !isValidSpeechRate(value.speechRate) ||
    (facts.contentMode === "ad"
      ? value.adTargetDuration === null
      : !isValidEpisodeTargetDuration(value.episodeTargetDuration))
  );
}

function LoadedProjectSettings({ projectName, loaded }: { projectName: string; loaded: LoadedSettings }) {
  const { t, i18n } = useTranslation("dashboard");
  const tab = parseTab(useSearch());
  const { facts, globals } = loaded;

  const { candidates, error: candidatesError, retrying: candidatesRetrying, reload: reloadCandidates } =
    useModelCandidates();
  useEffect(() => {
    void reloadCandidates();
  }, [reloadCandidates]);
  const catalogNames = useMemo(
    () => ({ provider_names: loaded.options.providerNames, model_names: loaded.options.modelNames }),
    [loaded.options],
  );
  const { providerNames, modelNames } = useDisplayNames(
    loaded.providers,
    loaded.customProviders,
    catalogNames,
    candidates,
  );

  const save = useCallback(
    async (value: ProjectSettingsForm, saved: ProjectSettingsForm): Promise<ProjectSettingsForm> => {
      if (basicsInvalid(value, facts)) {
        throw new Error(t("project_settings_invalid_fields", { tab: t("project_settings_tab_basics") }));
      }
      const patch = buildProjectPatch(value, saved, facts, globals);
      const changesTts = "audio_backend" in patch || "narration_voice" in patch || "narration_speed" in patch;
      const narrationProblem = changesTts ? narrationDeliveryProblem(value.narration) : null;
      if (narrationProblem) {
        throw new Error(t(narrationProblem === "model" ? "project_tts_model_required" : "project_narration_voice_required"));
      }
      const res = await API.updateProject(projectName, patch);
      useAppStore.getState().invalidateCapabilities();
      const next = keepSavedStylePreview(deriveForm(res.project, projectName, globals, null), saved);
      const file = pendingStyleUpload(value, saved);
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
    [projectName, facts, globals, t, i18n],
  );

  const allowNavigation = useCallback(
    (to: string) => {
      const url = new URL(to, "http://project-settings.invalid");
      const here = new URL(projectSettingsPath(projectName), "http://project-settings.invalid");
      return (
        decodeURIComponent(url.pathname).toLowerCase() === decodeURIComponent(here.pathname).toLowerCase() &&
        isFormTab(parseTab(url.search))
      );
    },
    [projectName],
  );

  const unit = useEditUnit({ source: loaded.source, save, isEqual: formEqual, allowNavigation });
  const { value, savedValue, setValue } = unit;

  const stylePreview = value.style.kind === "image" ? value.style.preview : null;
  useEffect(() => {
    if (!stylePreview?.startsWith("blob:")) return;
    return () => URL.revokeObjectURL(stylePreview);
  }, [stylePreview]);

  const overrides = countModelOverrides(value.models, value.models.generateAudio);
  const badges = {
    basics: <TabBadge dirty={tabDirty("basics", value, savedValue)} />,
    style: <TabBadge dirty={tabDirty("style", value, savedValue)} />,
    models: <TabBadge overrides={overrides} dirty={tabDirty("models", value, savedValue)} />,
    voice: <TabBadge dirty={tabDirty("voice", value, savedValue)} />,
  };

  const usesReferenceImages = facts.generationRoute === "reference_video";
  const t2iModel = executingImageModel(value.models, globals, "t2i");
  const modelValue: ModelConfigValue = {
    ...value.models,
    videoResolution: value.models.modelResolutions[executingVideoModel(value.models, globals, usesReferenceImages)] ?? null,
    videoResolutions: value.models.modelResolutions,
    imageResolution: value.models.modelResolutions[t2iModel] ?? null,
    imageResolutions: value.models.modelResolutions,
  };

  let content: ReactNode;
  switch (tab) {
    case "basics":
      content = <BasicsTab value={value} savedValue={savedValue} onChange={setValue} facts={facts} />;
      break;
    case "style":
      content = <StyleTab value={value.style} onChange={(style) => setValue((prev) => ({ ...prev, style }))} />;
      break;
    case "models":
      content = (
        <div className="flex flex-col gap-6">
          <TabHeader title={t("project_settings_tab_models")} />
          <ModelConfigSection
            projectName={projectName}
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
            providers={loaded.providers}
            customProviders={loaded.customProviders}
            options={{
              videoBackends: loaded.options.videoBackends,
              imageBackends: loaded.options.imageBackends,
              textBackends: loaded.options.textBackends,
              providerNames,
              modelNames,
            }}
            candidates={candidates}
            candidatesError={
              candidatesError ? { onRetry: () => void reloadCandidates(), retrying: candidatesRetrying } : undefined
            }
            globalDefaults={globals}
            videoGenerateAudio={value.models.generateAudio}
            globalVideoGenerateAudio={loaded.globalGenerateAudio}
            onVideoGenerateAudioChange={(generateAudio) =>
              setValue((prev) => ({ ...prev, models: { ...prev.models, generateAudio } }))
            }
            usesReferenceImages={usesReferenceImages}
            showOverrideSources
            enable={facts.contentMode === "ad" ? { duration: false } : undefined}
          />
        </div>
      );
      break;
    case "voice":
      content = (
        <VoiceTab
          value={value}
          onChange={setValue}
          generationRoute={facts.generationRoute}
          narrationDefaults={loaded.narrationDefaults}
          audioBackends={loaded.options.audioBackends}
          providerNames={providerNames}
          modelNames={modelNames}
          lifecycle={candidates?.lifecycle}
        />
      );
      break;
    case "memory":
      content = (
        <div className="flex flex-col gap-6">
          <AgentProfileStatusRow projectName={projectName} />
          <TabHeader title={t("agent_memory_project_title")} description={t("agent_memory_project_desc")} />
          <ProjectMemoryFiles projectName={projectName} />
        </div>
      );
      break;
    case "mcp":
      content = <McpServersSection scope="project" scopeId={projectName} />;
      break;
    case "files":
      content = null;
      break;
  }

  return (
    <SettingsShell
      projectName={projectName}
      title={projectTitle(loaded, t)}
      badges={badges}
    >
      {content}
      {isFormTab(tab) && (
        <PageShellFooter>
          <SaveBar unit={unit} />
        </PageShellFooter>
      )}
    </SettingsShell>
  );
}
