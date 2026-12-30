import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import { AlertTriangle, AudioLines, Settings2 } from "lucide-react";
import { enqueueNarration } from "@/actions/generation";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { useTtsModelCapabilities } from "@/hooks/useTtsModelCapabilities";
import { useGenerationEstimate } from "@/hooks/useGenerationEstimate";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { isResourceBusy, useActiveResourceIds, useLatestTasksByResource } from "@/stores/tasks-store";
import { errMsg } from "@/utils/async";
import { hasSpokenText, promptHasCharacterSpeech } from "@/utils/reference-mentions";
import type { Kind, Shot } from "../script/content";
import { InlineAudioPlayer } from "../shared/InlineAudioPlayer";
import { useMediaModelConfig } from "../shared/useMediaModelConfig";
import { useStudio, useStudioProject } from "../studio-context";
import type { EpisodeScriptRead, ShotFacts } from "./episode-shots";
import { isDirty, isShotDraftPending, shotDraftKey, useShotDrafts } from "./shot-draft";
import { ShotEstimateFailure } from "./ShotEstimate";

export function narrationText(kind: Kind, row: Shot) {
  const text = kind === "segments" ? row.novel_text : kind === "shots" ? row.voiceover_text : row.voiceover;
  return text && hasSpokenText(text) ? text : null;
}

export function narrationPath(row: Shot) {
  return (row.generated_assets as { narration_audio?: string } | undefined)?.narration_audio;
}

export function useNarrationSetup(enabled = true) {
  const project = useStudioProject();
  const inherit = project?.narration_delivery === "use_tts" && !project.audio_backend;
  const config = useMediaModelConfig(enabled && inherit ? "narration" : null);
  const backend = inherit ? config?.settings.default_audio_backend : project?.audio_backend;
  const voice = inherit ? config?.settings.narration_voice : project?.narration_voice;
  const capabilities = useTtsModelCapabilities(
    enabled && project?.narration_delivery === "use_tts" && !voice?.trim() ? backend ?? "" : "",
  );
  if (!project || !enabled || (inherit && config === undefined)) return "loading";
  if (project.narration_delivery !== "use_tts") return "post";
  const configured = backend && (voice?.trim() || capabilities?.supportedVoiceSources.includes("prompt_only"));
  return configured ? "ready" : "setup";
}

export function NarrationSetup({ mode, surface, close, disabled }: {
  mode: ReturnType<typeof useNarrationSetup>;
  surface: "shot" | "batch" | "export";
  close?: () => void;
  disabled?: boolean;
}) {
  const { location, go } = useStudio();
  const { t } = useTranslation("dashboard");
  const configure = () => {
    close?.();
    go({ ...location, view: "settings", settingsTab: "voice" });
  };
  if (mode === "loading" || mode === "ready") return null;
  if (surface === "export") return mode === "post"
    ? <span className="text-xs text-muted-foreground">{t("narration_post_export")}</span>
    : <Button size="sm" disabled={disabled} onClick={configure}>{t("narration_configure")}</Button>;
  if (mode === "post") return (
    <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-xs text-muted-foreground">
      <span>{t(surface === "batch" ? "narration_post_batch" : "narration_post_shot")}</span>
      <Button size="xs" variant="ghost" onClick={configure}>{t("narration_settings")}</Button>
    </div>
  );
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-warn/25 bg-warn/8 py-2 pr-2 pl-3">
      <span className="text-xs font-medium text-foreground/90">{t("narration_setup_hint")}</span>
      <Button size="xs" variant="outline" className="rounded-full" onClick={configure}>
        <Settings2 aria-hidden />{t("narration_configure")}
      </Button>
    </div>
  );
}

export function MixedSpeechAlert() {
  const { t } = useTranslation("dashboard");
  return (
    <div
      role="alert"
      data-testid="mixed-speech-alert"
      className="flex items-start gap-2 rounded-xl border border-warn/35 bg-warn/10 px-3 py-2 text-xs leading-relaxed text-warn"
    >
      <AlertTriangle aria-hidden className="mt-0.5 size-3.5 shrink-0" />
      <span>{t("shots_mixed_speech_warning")}</span>
    </div>
  );
}

interface Props {
  read: EpisodeScriptRead;
  shot: ShotFacts;
  disabled: boolean;
}

export function useShotNarration(read: EpisodeScriptRead, shot: ShotFacts) {
  const { location: { project, episode } } = useStudio();
  const { file, kind } = read;
  const draft = useShotDrafts(s => s.drafts[shotDraftKey({ project, episode: episode!, id: shot.id })]);
  const dirty = isDirty(draft) || isShotDraftPending(draft);
  const row = draft ? { ...draft.original, ...draft.patch } : shot.row;
  const text = narrationText(kind, row);
  const path = narrationPath(shot.row);
  const fingerprint = useProjectsStore(s => path ? s.getAssetFingerprint(path) : null);
  const mixed = !!text && promptHasCharacterSpeech(kind === "video_units" ? row.text : row.video_prompt);
  const setup = useNarrationSetup(!mixed);
  const request = useMemo(() => setup === "ready" && path && episode
    ? { scope: "batch" as const, action: "narration_audio" as const, episode_id: episode, unit_ids: [shot.id], force: false }
    : null, [setup, path, episode, shot.id]);
  const state = useGenerationEstimate(request, project);
  const busy = useActiveResourceIds("tts", project).has(shot.id);
  const queued = useLatestTasksByResource(project, "tts").get(shot.id)?.status === "queued";
  const usable = !!path && setup !== "loading" && (setup === "ready"
    ? state?.status === "ready" && state.estimate.skipped.some(item => item.unit_id === shot.id && item.reason === "reuse")
    : fingerprint != null);
  const canSpeak = !!text && !row.needs_replan;
  const src = usable ? API.getFileUrl(project, path, fingerprint) : null;
  const blocked = !canSpeak || dirty || busy || !file || read.revision === null || state?.status === "loading";
  const failure = !busy && state?.status === "failed" ? state : null;
  const generate = async () => {
    if (blocked || !file || isResourceBusy("tts", project, shot.id)) return;
    try {
      await enqueueNarration(project, file, shot.id);
    } catch (error) {
      useAppStore.getState().pushToast(errMsg(error), "error");
    }
  };

  return { mixed, canSpeak, setup, state, usable, src, busy, queued, dirty, blocked, failure, generate } as const;
}

export function NarrationPreview({ src, description }: { src: string; description: string | null }) {
  const { t } = useTranslation("dashboard");
  return (
    <div className="flex items-center gap-2 rounded-xl border border-border/50 bg-background/70 px-2.5 py-1.5">
      <InlineAudioPlayer key={src} src={src} label={t("narration_preview")} description={description ?? undefined} />
    </div>
  );
}

export function NarrationAction({ read, shot, disabled }: Props) {
  const { t } = useTranslation("dashboard");
  const { mixed, canSpeak, setup, usable, src, busy, queued, dirty, blocked, failure, generate } = useShotNarration(read, shot);
  if (mixed) return <MixedSpeechAlert />;
  if (failure) return <ShotEstimateFailure failure={failure} />;
  if (!usable && !canSpeak) return null;
  return <>
    {src && <NarrationPreview src={src} description={narrationText(read.kind, shot.row)} />}
    {canSpeak && (setup !== "ready" ? (
      !(setup === "post" && usable) && <NarrationSetup mode={setup} surface="shot" />
    ) : (
      <div className="space-y-1.5 border-t border-border/45 pt-2.5">
        <Button variant={usable ? "outline" : "default"} className="h-auto min-h-9 w-full whitespace-normal"
          disabled={disabled || blocked}
          onClick={() => void generate()}>
          <AudioLines aria-hidden />
          {busy ? t(queued ? "narration_queued" : "narration_generating")
            : t(usable ? "narration_regenerate" : "narration_generate")}
        </Button>
        {dirty && <p className="text-xs text-muted-foreground">{t("narration_save_first")}</p>}
      </div>
    ))}
  </>;
}
