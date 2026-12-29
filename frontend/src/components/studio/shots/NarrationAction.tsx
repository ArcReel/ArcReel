import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { AudioLines, Settings2 } from "lucide-react";
import { enqueueNarration } from "@/actions/generation";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { useGenerationEstimate } from "@/hooks/useGenerationEstimate";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { isResourceBusy, useActiveResourceIds, useLatestTasksByResource } from "@/stores/tasks-store";
import { errMsg } from "@/utils/async";
import { hasSpokenText, promptHasCharacterSpeech } from "@/utils/reference-mentions";
import type { Kind, Shot } from "../script/content";
import { useMediaModelConfig } from "../shared/useMediaModelConfig";
import { useStudio, useStudioProject } from "../studio-context";
import type { EpisodeScriptRead, ShotFacts } from "./episode-shots";
import { isDirty, isShotDraftPending, shotDraftKey, useShotDrafts } from "./shot-draft";
import { ShotEstimateFailure } from "./ShotEstimate";

function narrationText(kind: Kind, row: Shot) {
  if (row.needs_replan || promptHasCharacterSpeech(kind === "video_units" ? row.text : row.video_prompt)) return null;
  const text = kind === "segments" ? row.novel_text : kind === "shots" ? row.voiceover_text : row.voiceover;
  return text && hasSpokenText(text) ? text : null;
}

interface Props {
  read: EpisodeScriptRead;
  target: ShotFacts | "episode";
  disabled?: boolean;
  checkSelection?: () => Promise<boolean>;
  close?: () => void;
}

export function NarrationAction({ read, target, disabled, checkSelection, close }: Props) {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const { project, episode } = location;
  const settings = useStudioProject();
  const { file, kind } = read;
  const shot = target === "episode" ? null : target;
  const drafts = useShotDrafts(s => s.drafts);
  const key = (id: string) => shotDraftKey({ project, episode: episode!, id });
  const draft = shot && drafts[key(shot.id)];
  const text = shot && narrationText(kind, draft ? { ...draft.original, ...draft.patch } : shot.row);
  const eligible = shot ? !!text : read.shots.some(item => narrationText(kind, item.row));
  const path = (shot?.row.generated_assets as { narration_audio?: string } | undefined)?.narration_audio;
  const fingerprint = useProjectsStore(s => path ? s.getAssetFingerprint(path) : null);
  const inherit = settings?.narration_delivery === "use_tts" && !settings.audio_backend;
  const config = useMediaModelConfig(inherit && eligible ? file : null);
  const configured = settings?.narration_delivery === "use_tts" && (inherit
    ? config?.settings.default_audio_backend && config.settings.narration_voice?.trim()
    : settings.audio_backend && settings.narration_voice?.trim());
  const checkAudio = eligible && configured && (!shot || !!path);
  const request = useMemo(() => checkAudio && episode
    ? { scope: "batch", action: "narration_audio", episode_id: episode } as const : null,
    [checkAudio, episode]);
  const state = useGenerationEstimate(request, project);
  const estimate = state?.status === "ready" ? state.estimate : null;
  const active = useActiveResourceIds("tts", project);
  const tasks = useLatestTasksByResource(project, "tts");
  const [checking, setChecking] = useState(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  if (!eligible || !file || !episode || !settings || (inherit && config === undefined)) return null;

  const ids = shot ? [shot.id] : estimate?.targets.map(row => row.unit_id) ?? [];
  const busy = shot ? active.has(shot.id) : read.shots.some(item => active.has(item.id));
  const queued = shot && tasks.get(shot.id)?.status === "queued";
  const unsaved = (values: typeof drafts) => ids.some(id => {
    const current = values[key(id)];
    return isDirty(current) || isShotDraftPending(current);
  });
  const dirty = unsaved(drafts);
  const audio = shot && path && (configured
    ? estimate?.skipped.some(row => row.unit_id === shot.id && row.reason === "reuse")
    : fingerprint != null);
  const blocked = disabled || checking || busy || dirty || read.revision === null || !ids.length || state?.status === "loading";
  const generate = async () => {
    if (blocked) return;
    setChecking(true);
    try {
      if (checkSelection && !await checkSelection()) return;
      if (!mounted.current) return;
      if (unsaved(useShotDrafts.getState().drafts) || ids.some(id => isResourceBusy("tts", project, id))) return;
      await enqueueNarration(project, file, shot ? shot.id : ids);
    } catch (error) {
      useAppStore.getState().pushToast(errMsg(error), "error");
    } finally {
      if (mounted.current) setChecking(false);
    }
  };

  const configure = () => {
    close?.();
    go({ ...location, view: "settings", settingsTab: "voice" });
  };
  if (!busy && state?.status === "failed") return <ShotEstimateFailure failure={state} />;
  if (!shot && configured && !busy && !ids.length) return null;
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2 text-xs">
      {!configured && !busy ? (
        <Button size="sm" variant="outline" disabled={disabled} onClick={configure}>
          <Settings2 aria-hidden />{t("narration_configure")}
        </Button>
      ) : (
        <Button size="sm" variant="outline" className="h-auto min-h-7 whitespace-normal" disabled={blocked} onClick={() => void generate()}>
          <AudioLines aria-hidden />
          {busy ? t(queued ? "narration_queued" : "narration_generating")
            : !shot ? t("narration_fill", { total: ids.length })
            : t(audio ? "narration_regenerate" : "narration_generate")}
        </Button>
      )}
      {dirty && <span className="text-muted-foreground">{t("narration_save_first")}</span>}
      {audio && !dirty && (
        // eslint-disable-next-line jsx-a11y/media-has-caption -- 单镜配音没有定时字幕轨，直接提供合成原文。
        <audio controls preload="none" className="h-9 w-full" aria-label={t("narration_preview")}
          aria-description={text ?? undefined} src={API.getFileUrl(project, path, fingerprint)} />
      )}
    </div>
  );
}
