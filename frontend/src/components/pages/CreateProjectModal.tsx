import { useEffect, useId, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { useLocation } from "wouter";
import { useTranslation } from "react-i18next";
import { Loader2 } from "lucide-react";
import { studioProjectPath } from "@/components/studio/studio-location";
import { API } from "@/api";
import type { ModelSettingEntry } from "@/types";
import { useProjectsStore } from "@/stores/projects-store";
import { useAppStore } from "@/stores/app-store";
import { DEFAULT_TEMPLATE_ID, warmStyleThumbnails } from "@/data/style-templates";
import { errMsg, fallbackOnNonAbort, voidCall, voidPromise } from "@/utils/async";
import { styleUploadFailureReason } from "@/utils/projects/style-upload-error";
import { formatNameList } from "@/utils/list-format";
import { catalogDisplayNames, catalogDurations } from "@/utils/providers/provider-models";
import { Button } from "@/components/ui/button";
import { Dialog, DialogBody, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { isValidEpisodeTargetDuration } from "@/components/shared/model-config/episode-target-duration";
import { isValidSpeechRate } from "@/components/shared/model-config/speech-rate";
import { executingImageModel, executingVideoModel } from "@/components/shared/model-config/model-layers";
import type { ModelConfigValue } from "@/components/shared/model-config/ModelConfigSection";
import { narrationDeliveryProblem, type NarrationDeliveryValue } from "@/components/shared/model-config/narration-delivery";
import type { StylePickerValue } from "@/components/shared/model-config/StylePicker";
import { WizardStepBasics, type WizardBasicsValue } from "./create-project/WizardStepBasics";
import { INHERITED_MODELS } from "./create-project/inherited-models";
import {
  WizardStepStyle,
  type WizardDurationValue,
  type WizardGenerationData,
} from "./create-project/WizardStepStyle";
import { WizardStepper, type WizardStep } from "./create-project/WizardStepper";

async function loadGenerationData(signal: AbortSignal) {
  const [sysConfig, providersRes, customRes, narrationDefaults, auto] = await Promise.all([
    API.getSystemConfig({ signal }),
    API.getProviders({ signal }),
    API.listCustomProviders({ signal }),
    API.getNarrationDefaults({ signal }).catch(fallbackOnNonAbort("create-project:narration-defaults", null, signal)),
    API.getAutoBackends({ signal }).catch(fallbackOnNonAbort("create-project:auto-backends", null, signal)),
  ]);
  const catalogNames = catalogDisplayNames(providersRes.providers, customRes.providers);
  const data: WizardGenerationData = {
    narrationDefaults,
    options: {
      video: sysConfig.options.video_backends,
      image: sysConfig.options.image_backends,
      text: sysConfig.options.text_backends,
      audio: sysConfig.options.audio_backends ?? [],
      providerNames: { ...catalogNames.providerNames, ...(sysConfig.options.provider_names ?? {}) },
      modelNames: { ...catalogNames.modelNames, ...(sysConfig.options.model_names ?? {}) },
    },
    providers: providersRes.providers,
    customProviders: customRes.providers,
    globalDefaults: {
      video: sysConfig.settings.default_video_backend ?? "",
      videoI2V: sysConfig.settings.default_video_backend_i2v ?? "",
      videoR2V: sysConfig.settings.default_video_backend_r2v ?? "",
      image: sysConfig.settings.default_image_backend ?? "",
      imageT2I: sysConfig.settings.default_image_backend_t2i ?? "",
      imageI2I: sysConfig.settings.default_image_backend_i2i ?? "",
      textDefault: sysConfig.settings.default_text_backend ?? "",
      textSimple: sysConfig.settings.text_backend_simple ?? "",
      textComplex: sysConfig.settings.text_backend_complex ?? "",
      textReasoningSimple: sysConfig.settings.text_reasoning_effort_simple ?? "",
      textReasoningComplex: sysConfig.settings.text_reasoning_effort_complex ?? "",
      auto,
    },
  };
  return data;
}

export function CreateProjectModal() {
  const { t, i18n } = useTranslation(["dashboard", "common", "templates"]);
  const [, navigate] = useLocation();
  const setShowCreateModal = useProjectsStore((s) => s.setShowCreateModal);
  const hintId = useId();
  const bodyRef = useRef<HTMLDivElement>(null);
  const titleRef = useRef<HTMLInputElement>(null);

  const [step, setStep] = useState<WizardStep>(1);
  const [basics, setBasics] = useState<WizardBasicsValue>({
    title: "",
    contentMode: null,
    aspectRatio: "9:16",
    generationRoute: null,
    gridStoryboard: false,
  });
  const [duration, setDuration] = useState<WizardDurationValue>({
    targetDuration: 60,
    episodeTargetDuration: null,
    speechRate: null,
  });
  const [models, setModels] = useState<ModelConfigValue>(INHERITED_MODELS);
  const [narration, setNarration] = useState<NarrationDeliveryValue>({
    override: false,
    delivery: "post_production",
    audioBackend: "",
    narrationVoice: "",
    narrationSpeed: null,
  });
  const [style, setStyle] = useState<StylePickerValue>({
    mode: "template",
    templateId: DEFAULT_TEMPLATE_ID,
    activeCategory: "live",
    uploadedFile: null,
    uploadedPreview: null,
  });
  const [creating, setCreating] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(false);

  useEffect(warmStyleThumbnails, []);

  const [generationData, setGenerationData] = useState<WizardGenerationData | null>(null);
  const [generationError, setGenerationError] = useState<string | null>(null);

  // react-doctor-disable-next-line react-doctor/no-set-state-after-await-in-effect -- await 后的写入都先检查 controller.signal.aborted，cleanup 中 abort 作废上一轮
  useEffect(() => {
    const controller = new AbortController();
    voidCall((async () => {
      try {
        const data = await loadGenerationData(controller.signal);
        if (controller.signal.aborted) return;
        setGenerationData(data);
        setGenerationError(null);
      } catch (err) {
        if (!controller.signal.aborted) setGenerationError(errMsg(err));
      }
    })());
    return () => controller.abort();
  }, [i18n.language]);

  const close = () => setShowCreateModal(false);

  const handleBasicsChange = (next: WizardBasicsValue) => {
    setBasics(next);
    if (next.generationRoute === basics.generationRoute) return;
    const globals = generationData?.globalDefaults ?? { video: "", videoI2V: "", videoR2V: "" };
    const before = executingVideoModel(models, globals, basics.generationRoute === "reference_video");
    const after = executingVideoModel(models, globals, next.generationRoute === "reference_video");
    const nextDurations = catalogDurations(
      generationData?.providers ?? [],
      generationData?.customProviders ?? [],
      after,
    );
    setModels((prev) => ({
      ...prev,
      videoResolution: before !== after ? null : prev.videoResolution,
      defaultDuration:
        prev.defaultDuration !== null && nextDurations?.includes(prev.defaultDuration) ? prev.defaultDuration : null,
    }));
  };

  const isAd = basics.contentMode === "ad";

  const narrationProblem = narrationDeliveryProblem(narration);
  const missing: string[] = [];
  const invalid: string[] = [];
  if (step === 1) {
    if (!basics.title.trim()) missing.push(t("project_title"));
    if (!basics.contentMode) missing.push(t("content_mode"));
    if (!basics.generationRoute) missing.push(t("generation_route"));
  } else {
    if (isAd && duration.targetDuration === null) invalid.push(t("wizard_ad_total_duration"));
    if (!isAd && !isValidEpisodeTargetDuration(duration.episodeTargetDuration)) {
      invalid.push(t("wizard_item_episode_target_duration"));
    }
    if (!isValidSpeechRate(duration.speechRate)) invalid.push(t("wizard_item_speech_rate"));
    if (narrationProblem === "model") missing.push(t("project_tts_model_label"));
    if (narrationProblem === "voice") missing.push(t("narration_voice_label"));
  }
  const generationLoading = step === 2 && !generationData && !generationError;
  const hasProblems = missing.length > 0 || invalid.length > 0;
  const blocked = (step === 1 && hasProblems) || generationLoading;
  const hint =
    missing.length > 0
      ? t("wizard_missing", { items: formatNameList(missing, i18n.language) })
      : invalid.length > 0
        ? t("wizard_invalid", { items: formatNameList(invalid, i18n.language) })
        : null;

  const goTo = (next: WizardStep) => {
    setStep(next);
    if (bodyRef.current) bodyRef.current.scrollTop = 0;
  };

  const handleCreate = async () => {
    const { contentMode, generationRoute } = basics;
    if (!contentMode || !generationRoute) return;
    setCreating(true);
    try {
      const globals = generationData?.globalDefaults ?? {
        video: "",
        videoI2V: "",
        videoR2V: "",
        image: "",
        imageT2I: "",
        imageI2I: "",
      };
      const executingVideo = executingVideoModel(models, globals, generationRoute === "reference_video");
      const executingImage = executingImageModel(models, globals, "t2i");
      const executingImageI2I = executingImageModel(models, globals, "i2i");
      const t2iResolution = models.imageResolutions?.[executingImage] ?? null;
      const i2iResolution = models.imageResolutions?.[executingImageI2I] ?? null;
      const modelSettings: Record<string, ModelSettingEntry> = {};
      if (executingVideo && models.videoResolution) {
        modelSettings[executingVideo] = { resolution: models.videoResolution };
      }
      if (executingImage && (t2iResolution || models.imageQuality)) {
        modelSettings[executingImage] = {
          ...(t2iResolution ? { resolution: t2iResolution } : {}),
          ...(models.imageQuality ? { quality: models.imageQuality } : {}),
        };
      }
      if (executingImageI2I && executingImageI2I !== executingImage && i2iResolution) {
        modelSettings[executingImageI2I] = { resolution: i2iResolution };
      }

      const resp = await API.createProject({
        title: basics.title.trim(),
        content_mode: contentMode,
        aspect_ratio: basics.aspectRatio,
        generation_mode: generationRoute,
        grid_storyboard: basics.gridStoryboard,
        ...(duration.speechRate !== null ? { speech_rate_units_per_second: duration.speechRate } : {}),
        ...(contentMode === "ad"
          ? { target_duration: duration.targetDuration ?? undefined, brief: basics.brief?.trim() ? basics.brief : undefined }
          : {
              default_duration: models.defaultDuration,
              ...(duration.episodeTargetDuration !== null
                ? { episode_target_duration: duration.episodeTargetDuration }
                : {}),
            }),
        style_template_id: style.mode === "template" ? style.templateId : null,
        video_backend: models.videoBackend || null,
        default_image_backend: models.imageBackendDefault || null,
        default_text_backend: models.textBackendDefault || null,
        text_backend_simple: models.textBackendSimple || null,
        text_backend_complex: models.textBackendComplex || null,
        text_reasoning_effort_simple: models.textReasoningEffortSimple || null,
        text_reasoning_effort_complex: models.textReasoningEffortComplex || null,
        ...(Object.keys(modelSettings).length > 0 ? { model_settings: modelSettings } : {}),
        narration_delivery: narration.delivery,
        ...(narration.override
          ? {
              audio_backend: narration.audioBackend,
              narration_voice: narration.narrationVoice.trim(),
              narration_speed: narration.narrationSpeed,
            }
          : {}),
      });

      if (style.mode === "custom" && style.uploadedFile) {
        try {
          await API.uploadStyleImage(resp.name, style.uploadedFile);
        } catch (err) {
          const detail = styleUploadFailureReason(err, i18n.t("errors:upload_failed"));
          useAppStore
            .getState()
            .pushToast(
              detail
                ? t("style_upload_failed_with_reason", { message: detail })
                : t("style_upload_failed_hint"),
              "warning",
            );
        }
      }

      setShowCreateModal(false);
      navigate(isAd ? studioProjectPath(resp.name) : `/app/projects/${resp.name}`);
    } catch (err) {
      useAppStore.getState().pushToast(t("create_project_failed", { message: errMsg(err) }), "error");
      setCreating(false);
    }
  };

  const revealProblem = () => {
    if (narrationProblem && !advancedOpen) flushSync(() => setAdvancedOpen(true));
    const body = bodyRef.current;
    if (!body) return;
    const ttsModel = t("project_tts_model_label");
    const target =
      body.querySelector<HTMLElement>('[aria-invalid="true"]') ??
      (narrationProblem === "model"
        ? [...body.querySelectorAll<HTMLElement>("[aria-label]")].find((el) => el.getAttribute("aria-label") === ttsModel)
        : undefined);
    target?.focus();
    target?.scrollIntoView?.({ block: "center" });
  };

  const handleNext = () => {
    if (blocked) return;
    if (step === 1) {
      goTo(2);
      return;
    }
    if (hasProblems) {
      revealProblem();
      return;
    }
    voidPromise(handleCreate)();
  };

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !creating) close();
      }}
    >
      <DialogContent size="wizard" initialFocus={titleRef}>
        <DialogHeader>
          <DialogTitle>{t("new_project")}</DialogTitle>
          <div className="mt-1.5">
            <WizardStepper current={step} />
          </div>
        </DialogHeader>

        <DialogBody ref={bodyRef}>
          {step === 1 && <WizardStepBasics value={basics} onChange={handleBasicsChange} titleRef={titleRef} />}
          {step === 2 && (
            <WizardStepStyle
              stylePick={style}
              onStylePickChange={setStyle}
              isAd={isAd}
              usesReferenceImages={basics.generationRoute === "reference_video"}
              duration={duration}
              onDurationChange={setDuration}
              models={models}
              onModelsChange={setModels}
              narration={narration}
              onNarrationChange={setNarration}
              data={generationData}
              error={generationError}
              advancedOpen={advancedOpen}
              onAdvancedOpenChange={setAdvancedOpen}
            />
          )}
        </DialogBody>

        <DialogFooter>
          <Button variant="ghost" onClick={close} disabled={creating}>
            {t("common:cancel")}
          </Button>
          <p id={hintId} className="min-w-0 flex-1 text-right text-xs text-muted-foreground">
            {hint}
          </p>
          {step > 1 && (
            <Button variant="outline" onClick={() => goTo(1)} disabled={creating}>
              {t("templates:prev_step")}
            </Button>
          )}
          <Button onClick={handleNext} disabled={blocked || creating} aria-describedby={hint ? hintId : undefined}>
            {creating && <Loader2 data-icon="inline-start" className="animate-spin" aria-hidden />}
            {step === 2 ? t("create_project") : t("templates:next_step")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
