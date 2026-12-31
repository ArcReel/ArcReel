import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Loader2, Mic, Pause, Play } from "lucide-react";
import { enqueueCharacterVoiceSample } from "@/actions/generation";
import { API } from "@/api";
import type { VoiceSampleSelection } from "@/api/generation";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { SegmentedControl } from "@/components/ui/segmented-control";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { NarrationVoiceInput } from "@/components/shared/model-config/NarrationVoiceInput";
import { Textarea } from "@/components/ui/textarea";
import { useAppStore } from "@/stores/app-store";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { useTasksStore } from "@/stores/tasks-store";
import { isTerminalStatus, type VoiceSourceKind } from "@/types";
import { isAssetBusy, useAssetBusy } from "./model/assetBusyGuard";
import { useTrackWrite } from "./model/useAssetWrites";
import { errMsg } from "@/utils/async";

const VOICE_SAMPLE_TEXT_MAX_LENGTH = 200;

interface VoiceOption {
  id: string;
  label: string;
}

interface VoiceSampleButtonProps {
  projectName: string;
  characterName: string;
  voiceStyle?: string;
  busy?: boolean;
  onSaved: () => Promise<unknown> | void;
}

export function VoiceSampleButton({
  projectName,
  characterName,
  voiceStyle = "",
  busy = false,
  onSaved,
}: VoiceSampleButtonProps) {
  const { t } = useTranslation("dashboard");
  const track = useTrackWrite();
  const occupied = useAssetBusy("voice", "character", projectName, characterName);
  const [open, setOpen] = useState(false);
  const [voicesLoading, setVoicesLoading] = useState(false);
  const [voicesConfigured, setVoicesConfigured] = useState(true);
  const [voices, setVoices] = useState<VoiceOption[]>([]);
  const [selectedVoice, setSelectedVoice] = useState("");
  const [sources, setSources] = useState<VoiceSourceKind[]>([]);
  const [mode, setMode] = useState<"design" | "preset" | "reference">("preset");
  const [description, setDescription] = useState("");
  const [reference, setReference] = useState<File | null>(null);
  const [canDirect, setCanDirect] = useState(false);
  const [closedVoices, setClosedVoices] = useState(false);
  const [direction, setDirection] = useState("");
  const styleOnOpen = useRef("");
  const [text, setText] = useState("");
  const [taskId, setTaskId] = useState<string | null>(null);
  const [localSubmitting, setLocalSubmitting] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [isPreviewPlaying, setIsPreviewPlaying] = useState(false);
  const previewAudioRef = useRef<HTMLAudioElement>(null);
  const voiceFieldId = useId();
  const textFieldId = useId();

  const audioConfigured = useConfigStatusStore((s) => s.availableMediaTypes.includes("audio"));

  const scope = useTasksStore((s) => s.refreshScope);
  const task = useTasksStore((s) => taskId === null ? undefined : s.rowsById.get(taskId));
  const missing = useTasksStore((s) => taskId !== null && s.tracked.get(taskId)?.status === "missing");

  useEffect(() => {
    if (!open || taskId === null || !scope || (scope.projectName !== null && scope.projectName !== projectName)) return;
    return useTasksStore.getState().retainTask(projectName, taskId);
  }, [open, projectName, scope, taskId]);

  const generating = localSubmitting || (taskId !== null && !missing && (!task || !isTerminalStatus(task.status)));
  const failed = !missing && task?.status === "failed";
  const succeeded = !missing && task?.status === "succeeded";
  const previewFilePath =
    succeeded && task?.result && typeof task.result.file_path === "string" ? task.result.file_path : null;
  const previewUrl = previewFilePath ? API.getFileUrl(projectName, previewFilePath, taskId) : null;

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    API.getAudioBackendVoices(projectName, { signal: controller.signal })
      .then((res) => {
        if (controller.signal.aborted) return;
        setVoicesConfigured(res.configured);
        const kinds = res.supported_voice_sources ?? ["preset"];
        setSources(kinds);
        setCanDirect(!!res.supports_direction);
        setClosedVoices(!!res.closed_voices);
        setMode(kinds.includes("design") && styleOnOpen.current ? "design" : "preset");
        setVoices(res.voices);
        setSelectedVoice((prev) => prev || res.voices[0]?.id || "");
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        useAppStore.getState().pushToast(errMsg(err), "error");
      })
      .finally(() => {
        if (!controller.signal.aborted) setVoicesLoading(false);
      });
    return () => controller.abort();
  }, [open, projectName]);

  const disabled = busy || occupied || !audioConfigured;

  const openModal = () => {
    if (disabled) return;
    if (busy || isAssetBusy("voice", "character", projectName, characterName)) {
      useAppStore.getState().pushToast(t("voice_sample_resource_busy"), "error");
      return;
    }
    styleOnOpen.current = voiceStyle.trim();
    setDescription(styleOnOpen.current);
    setMode("preset");
    setSources([]);
    setCanDirect(false);
    setClosedVoices(false);
    setDirection("");
    setReference(null);
    setVoices([]);
    setText(t("voice_sample_text_default"));
    setSelectedVoice("");
    setTaskId(null);
    setIsPreviewPlaying(false);
    setVoicesLoading(true);
    setOpen(true);
  };

  const close = () => {
    if (generating || confirming) return;
    setReference(null);
    setOpen(false);
  };

  const invalidateStalePreview = () => {
    if (succeeded) {
      setTaskId(null);
      setIsPreviewPlaying(false);
    }
  };

  const handleVoiceChange = (voiceId: string) => {
    setSelectedVoice(voiceId);
    invalidateStalePreview();
  };

  const handleTextChange = (value: string) => {
    setText(value);
    invalidateStalePreview();
  };

  const tooLarge = !!reference && reference.size > 5 * 1024 * 1024;
  const ready = !voicesLoading && voicesConfigured && (mode === "reference"
    ? !!reference && !tooLarge
    : !!text.trim() && !!(mode === "design" ? description : selectedVoice).trim());

  const handleGenerate = async () => {
    const trimmed = text.trim();
    const voice = selectedVoice.trim();
    if (!ready || generating || confirming) return;
    let selection: VoiceSampleSelection = voice;
    if (mode === "reference") {
      if (!reference) return;
      selection = { voice_source_kind: mode, reference_audio: reference };
    } else if (mode === "design") {
      selection = { voice_source_kind: mode, voice_description: description.trim() };
    } else if (direction.trim()) {
      selection = { voice_source_kind: mode, voice, direction: direction.trim() };
    }
    if (busy || isAssetBusy("voice", "character", projectName, characterName)) {
      useAppStore.getState().pushToast(t("voice_sample_resource_busy"), "error");
      return;
    }
    setLocalSubmitting(true);
    setTaskId(null);
    setIsPreviewPlaying(false);
    try {
      const res = await enqueueCharacterVoiceSample(projectName, characterName, mode === "reference" ? "" : trimmed, selection);
      setTaskId(res.taskIds[0] ?? null);
    } catch (err) {
      useAppStore.getState().pushToast(errMsg(err), "error");
    } finally {
      setLocalSubmitting(false);
    }
  };

  const handleConfirm = async () => {
    if (!taskId || !succeeded || confirming) return;
    if (busy || isAssetBusy("voice", "character", projectName, characterName)) {
      useAppStore.getState().pushToast(t("voice_sample_resource_busy"), "error");
      return;
    }
    setConfirming(true);
    try {
      await track(API.confirmCharacterVoiceSample(projectName, characterName, taskId).then(() => onSaved()));
      setReference(null);
      setOpen(false);
      setTaskId(null);
    } catch (err) {
      useAppStore.getState().pushToast(errMsg(err), "error");
    } finally {
      setConfirming(false);
    }
  };

  const voiceHint = voicesLoading
    ? t("voice_sample_voice_loading")
    : voices.length === 0
      ? t("voice_sample_no_voices")
      : t(closedVoices ? "narration_voice_hint_closed" : "project_narration_voice_hint_with_voices");
  const locked = generating || confirming;

  return (
    <>
      <span className="flex flex-col items-start gap-1">
        <Button variant="outline" size="sm" onClick={openModal} disabled={disabled}>
          <Mic aria-hidden data-icon="inline-start" />
          {t("voice_sample_action")}
        </Button>
        {audioConfigured ? null : (
          <span className="text-xs text-muted-foreground">{t("voice_sample_not_configured_hint")}</span>
        )}
      </span>

      <Dialog
        open={open}
        onOpenChange={(next) => {
          if (!next) close();
        }}
      >
        <DialogContent showCloseButton={false}>
          <DialogHeader>
            <DialogTitle>{t("voice_sample_modal_title")}</DialogTitle>
            <DialogDescription>{t("voice_sample_modal_desc", { name: characterName })}</DialogDescription>
          </DialogHeader>
          <DialogBody>
            {!voicesLoading && !voicesConfigured ? (
              <p className="text-sm text-muted-foreground">{t("voice_sample_not_configured_hint")}</p>
            ) : (
              <div className="flex flex-col gap-4">
                {sources.includes("design") && (
                  <SegmentedControl<"design" | "preset" | "reference">
                    label={t("voice_sample_modal_title")}
                    className="w-full"
                    value={mode}
                    options={(["design", "preset", "reference"] as const)
                      .filter((kind) => sources.includes(kind))
                      .map((kind) => ({ value: kind, label: t(`voice_sample_${kind}`), disabled: locked }))}
                    onChange={(kind) => {
                      if (mode === kind) return;
                      setMode(kind);
                      setReference(null);
                      setTaskId(null);
                      setIsPreviewPlaying(false);
                    }}
                  />
                )}
                {mode === "design" ? (
                  <div className="flex flex-col gap-1.5">
                    <Label htmlFor={voiceFieldId}>{t("voice_sample_description")}</Label>
                    <Textarea
                      id={voiceFieldId}
                      value={description}
                      disabled={locked}
                      maxLength={2000}
                      rows={3}
                      onChange={(e) => {
                        setDescription(e.target.value);
                        invalidateStalePreview();
                      }}
                    />
                  </div>
                ) : mode === "reference" ? (
                  <div className="flex flex-col gap-1.5">
                    <Label htmlFor={voiceFieldId}>{t("voice_sample_recording")}</Label>
                    <Input
                      type="file"
                      id={voiceFieldId}
                      accept=".mp3,.wav,.m4a,.flac"
                      aria-describedby={`${voiceFieldId}-hint`}
                      disabled={locked}
                      onChange={(e) => {
                        setReference(e.target.files?.[0] ?? null);
                        invalidateStalePreview();
                      }}
                    />
                    <p id={`${voiceFieldId}-hint`} className={tooLarge ? "text-xs text-destructive" : "text-xs text-muted-foreground"}>
                      {t("voice_sample_reference_hint")}
                    </p>
                  </div>
                ) : (
                  <div className="flex flex-col gap-1.5">
                    <Label htmlFor={voiceFieldId}>{t("voice_sample_voice_label")}</Label>
                    <NarrationVoiceInput
                      id={voiceFieldId}
                      value={selectedVoice}
                      onChange={handleVoiceChange}
                      voices={voices}
                      closedVoices={closedVoices}
                      loading={voicesLoading}
                      disabled={voicesLoading || locked}
                      aria-describedby={`${voiceFieldId}-hint`}
                    />
                    <p id={`${voiceFieldId}-hint`} className="text-xs text-muted-foreground">
                      {voiceHint}
                    </p>
                  </div>
                )}
                {mode === "preset" && canDirect && (
                  <div className="flex flex-col gap-1.5">
                    <Label htmlFor={`${voiceFieldId}-direction`}>{t("tts_direction")}</Label>
                    <Input
                      id={`${voiceFieldId}-direction`}
                      value={direction}
                      disabled={locked}
                      maxLength={1000}
                      placeholder={t("tts_direction_hint")}
                      onChange={(e) => {
                        setDirection(e.target.value);
                        invalidateStalePreview();
                      }}
                    />
                  </div>
                )}
                {mode !== "reference" && (
                  <div className="flex flex-col gap-1.5">
                    <Label htmlFor={textFieldId}>{t("voice_sample_text_label")}</Label>
                    <Textarea
                      id={textFieldId}
                      value={text}
                      onChange={(e) => handleTextChange(e.target.value)}
                      maxLength={VOICE_SAMPLE_TEXT_MAX_LENGTH}
                      rows={3}
                      disabled={locked}
                    />
                    <p className="text-xs text-muted-foreground">{t("voice_sample_text_hint")}</p>
                  </div>
                )}

                {(missing || failed) && (
                  <p role="alert" className="text-sm text-destructive">
                    {missing ? t("voice_sample_task_missing") : task?.error_message ?? t("voice_sample_task_failed")}
                  </p>
                )}

                {previewUrl && (
                  <div className="flex items-center gap-2 rounded-lg border border-border px-2.5 py-1.5">
                    {/* eslint-disable-next-line jsx-a11y/media-has-caption -- TTS 试听样本，无对白内容，无字幕源 */}
                    <audio
                      ref={previewAudioRef}
                      src={previewUrl}
                      className="hidden"
                      onPlay={() => setIsPreviewPlaying(true)}
                      onPause={() => setIsPreviewPlaying(false)}
                      onEnded={() => setIsPreviewPlaying(false)}
                    />
                    <Button
                      variant="outline"
                      size="icon-sm"
                      onClick={() => {
                        const audioEl = previewAudioRef.current;
                        if (!audioEl) return;
                        if (isPreviewPlaying) audioEl.pause();
                        else void audioEl.play();
                      }}
                      aria-label={isPreviewPlaying ? t("pause_audio_sample") : t("play_audio_sample")}
                    >
                      {isPreviewPlaying ? <Pause aria-hidden /> : <Play aria-hidden />}
                    </Button>
                    <span className="text-sm text-muted-foreground">{t("voice_sample_preview_label")}</span>
                  </div>
                )}
              </div>
            )}
          </DialogBody>
          <DialogFooter>
            <Button variant="outline" onClick={close} disabled={locked}>
              {t("common:cancel")}
            </Button>
            <Button
              variant={succeeded ? "outline" : "default"}
              onClick={() => void handleGenerate()}
              disabled={busy || occupied || locked || !ready}
            >
              {generating ? (
                <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />
              ) : (
                <Mic aria-hidden data-icon="inline-start" />
              )}
              {generating
                ? t("voice_sample_generating")
                : succeeded || failed || missing
                  ? t("voice_sample_regenerate")
                  : t("voice_sample_generate")}
            </Button>
            {succeeded && (
              <Button onClick={() => void handleConfirm()} disabled={confirming || busy || occupied}>
                {confirming ? <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" /> : null}
                {confirming ? t("voice_sample_confirming") : t("voice_sample_confirm")}
              </Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
