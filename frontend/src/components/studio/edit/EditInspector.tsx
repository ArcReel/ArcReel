import { useState, type KeyboardEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { AudioLines, Blend, Captions, ImageOff, Loader2, Music, Pencil, RotateCw, Scissors, Trash2, Volume2, VolumeX } from "lucide-react";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { AudioRoleSelect, RebindMaterial } from "./MaterialControls";
import { EDIT_TRANSITIONS, type AudioClip, type EditClip, type TimelineOperation } from "@/types/edit-timeline";
import { useStudioGlassReduced } from "@/studio-glass";
import { roundMs } from "./edit-operations";
import { useEditSession, type EditSession } from "./edit-session";
import { IssueList, issueLabels } from "./EditIssues";
import { isDirty, isShotDraftPending, shotDraftKey, useShotDrafts } from "../shots/shot-draft";
import { MediaScoreBadge } from "../shared/MediaScoreBadge";
import { type EpisodeScriptRead, type ShotFacts, useEpisodeScript, useShotEvaluations } from "../shots/episode-shots";
import { MixedSpeechAlert, NarrationPreview, NarrationSetup, narrationPath, narrationText, useShotNarration } from "../shots/NarrationAction";
import { ShotEstimateFailure } from "../shots/ShotEstimate";
import { GenerateButton } from "../shots/ShotInspector";
import { useThumbnails } from "./TrackClipVideo";
import { clipLabel, formatSeconds, timecode } from "./timeline-format";

function seconds(value: number) {
  return value.toFixed(2).replace(/(\.\d)0$/, "$1") + "s";
}

export function EditInspectorTitle() {
  const { t } = useTranslation("dashboard");
  const session = useEditSession();
  const { selection } = session;
  const readout = session.numericInput?.readout ?? session.view?.readout;
  const title = "min-w-0 flex-1 truncate text-sm font-medium";
  if (selection?.kind === "audio") {
    const sound = readout?.audio_clips.find((item) => item.id === selection.id);
    if (sound) return <>
      <Music aria-hidden className="mr-1 size-4 text-muted-foreground" />
      <h2 className={title}>{sound.name || t("edit_audio")}</h2>
      <span className="text-xs text-muted-foreground tabular-nums">{timecode(sound.start)}</span>
    </>;
  }
  const id = selection?.kind === "subtitle" ? selection.clipId : selection?.id;
  const clip = readout?.clips.find((item) => item.id === id);
  const pill = clip && <span className="max-w-1/3 shrink-0 truncate rounded-lg bg-primary/10 px-2 py-0.5 font-mono text-xs font-semibold text-primary" title={clip.unit_id ?? clip.material_id}>{clip.name ?? clip.unit_id ?? clip.material_id}</span>;
  if (selection?.kind === "subtitle") return <>
    <Captions aria-hidden className="mr-1 size-4 text-muted-foreground" />
    {pill}
    <h2 className={title}>{t("edit_subtitle_title", { n: selection.index + 1 })}</h2>
  </>;
  if (!clip) return <h2 className={title}>{t("edit_overview")}</h2>;
  const timing = timecode(clip.start) + " · " + seconds(clip.duration);
  return <>
    <h2 className="flex min-w-0 flex-1 items-center gap-2">
      {pill}
      <span className="truncate text-xs text-muted-foreground tabular-nums" title={timing}>{timing}</span>
      {clip.status !== "ready" && <span role="img" aria-label={t(`edit_clip_status_${clip.status}`)}
        title={t(`edit_clip_status_${clip.status}`)} className="size-1.5 shrink-0 rounded-full bg-warn" />}
    </h2>
    {clip.source_kind === "shot" && clip.status !== "unit_deleted" && <Button size="xs" variant="ghost" disabled={session.exportRevision === null}
      onClick={() => session.setPrompt(clip.unit_id)}><Pencil aria-hidden />{t("edit_prompt")}</Button>}
  </>;
}

/**
 * 剪辑检查器：按选中对象编辑片段、音频 或一句字幕；每次改动单独提交一次。
 * 输入框不随修订重建：没在输入时显示最新已保存值，输入中的内容不被其他窗口的保存刷掉。
 */
export function EditInspector() {
  const session = useEditSession();
  const { selection } = session;
  const clip = selection?.kind === "clip" ? session.view?.readout.clips.find((c) => c.id === selection.id) : undefined;
  return <>
    <div className="relative min-h-0 flex-1 overflow-y-auto p-3 max-md:overscroll-contain max-md:wrap-anywhere max-md:[&_[data-slot=select-trigger]]:min-h-[40px]"><InspectorContent /></div>
    <GenerationPanel clip={clip?.source_kind !== "shot" || clip.status === "ready" ? undefined : clip} />
  </>;
}

function GenerationPanel({ clip }: { clip?: EditClip }) {
  const reduced = useStudioGlassReduced("motion") || document.documentElement.dataset.sgMotion === "reduced";
  // 退场时冻结最后一段，重新选中缺素材片段时直接接管尚未收完的面板。
  const [last, setLast] = useState(clip);
  if (clip !== last && (clip || reduced)) setLast(clip);
  const shown = clip ?? last;
  return (
    <div className="edit-generation grid max-h-[45%] shrink-0 overflow-hidden" inert={!clip}
      onTransitionEnd={(event) => {
        if (!clip && event.target === event.currentTarget && event.propertyName === "grid-template-rows") setLast(undefined);
      }}>
      <div className="min-h-0 overflow-y-auto max-md:overscroll-contain max-md:wrap-anywhere">
        {shown && <GenerationFooter clip={shown} />}
      </div>
    </div>
  );
}

function GenerationFooter({ clip }: { clip: EditClip }) {
  const { t } = useTranslation("dashboard");
  const session = useEditSession();
  const read = useEpisodeScript();
  const shot = read.shots.find((item) => item.id === clip.unit_id);
  const draft = useShotDrafts((s) => s.drafts[shotDraftKey({ project: session.project, episode: session.episode, id: clip.unit_id ?? "" })]);
  const dirty = isDirty(draft) || isShotDraftPending(draft);
  const needsImage = shot && !shot.reference && !shot.image;
  const reason = clip.status === "video_missing"
    ? t(needsImage ? "edit_needs_board" : "edit_needs_video")
    : t(`edit_clip_status_${clip.status}`);
  const blocked = session.exportRevision === null || read.revision === null || clip.status === "unit_deleted";
  // 换镜重新估价时，为两行提示和生成操作留位，避免报价返回前面板短暂收缩。
  return <footer className={cn("flex flex-col gap-2.5 border-t border-border/70 bg-muted/30 p-3 text-xs text-muted-foreground",
    shot && !blocked && (needsImage ? "min-h-36" : "min-h-30"))}>
    <p className="flex items-center gap-2 text-sm font-medium text-foreground">
      <span className="size-1.5 rounded-full bg-warn" />{reason}
    </p>
    {clip.status === "video_short" && clip.missing != null && <p>{t("edit_clip_missing", { seconds: clip.missing })}</p>}
    {needsImage && <p>{t("shots_video_needs_image")}</p>}
    {dirty && <p>{t("shots_unsaved")}</p>}
    {session.exportRevision === null && <p>{t("edit_draft_leave_title")}</p>}
    {shot && !blocked &&
      <GenerateButton footer resource={needsImage ? "storyboard" : shot.reference ? "reference_video" : "video"}
        shot={shot} disabled={!!session.prompt} dirty={dirty} />}
  </footer>;
}

function InspectorContent() {
  const { t } = useTranslation("dashboard");
  const session = useEditSession();
  const { view, selection } = session;
  if (!view) return <p className="text-sm text-muted-foreground">{t("edit_view_loading")}</p>;
  const readout = session.numericInput?.readout ?? view.readout;
  const input = session.subtitleInput;
  if (input && !readout.clips.find((item) => item.id === input.clip)?.subtitles?.some((line) => line.index === input.index)) {
    return <SubtitleFields clipId={input.clip} index={input.index} source={input.source} session={session} />;
  }
  const clip = selection?.kind === "clip" ? readout.clips.find((item) => item.id === selection.id) : undefined;
  const sound = selection?.kind === "audio" ? readout.audio_clips.find((item) => item.id === selection.id) : undefined;
  if (clip) return <ClipFields key={clip.id} clip={clip} session={session} />;
  if (sound) return <AudioFields key={sound.id} item={sound} session={session} />;
  if (selection?.kind === "subtitle") {
    const { clipId, index, source } = selection;
    return <SubtitleFields key={`${clipId}:${index}`} clipId={clipId} index={index} source={source} session={session} />;
  }
  return (
    <div className="flex flex-col gap-3">
      <div className="surface-well space-y-1 rounded-xl p-3">
        <p className="truncate text-sm font-medium">{readout.timeline.name}</p>
        <p className="text-xs text-muted-foreground tabular-nums">
          {t("edit_inspector_summary", { count: readout.clips.length, duration: formatSeconds(readout.duration), revision: readout.revision })}
        </p>
      </div>
      <IssueList
        issues={view.readout.issues}
        labels={issueLabels(view.readout, t("edit_audio"))}
        onSelectClip={(id) => session.select({ kind: view.readout.audio_clips.some((item) => item.id === id) ? "audio" : "clip", id })}
      />
    </div>
  );
}

function editable(session: EditSession) {
  return !session.readOnly && !session.saving && !session.draft;
}

function Section({ icon, label, detail, children }: { icon: ReactNode; label: string; detail?: ReactNode; children: ReactNode }) {
  return <section className="space-y-2.5 border-t border-border/60 pt-3.5 first:border-0 first:pt-0">
    <div className="flex items-center justify-between gap-2">
      <h3 className="flex items-center gap-1.5 text-sm font-medium [&>svg]:size-3.5 [&>svg]:text-muted-foreground">
        {icon}{label}
      </h3>
      {detail && <span className="text-xs text-muted-foreground tabular-nums">{detail}</span>}
    </div>
    {children}
  </section>;
}

interface NumericField {
  field: string;
  value: number;
  label: string;
  disabled: boolean;
  prepare: (value: number) => { summary: string; operation: TimelineOperation };
}

/** 秒数和音量共用一次输入。检查器切到抽屉时会卸载，原始读回和待提交操作一起交给会话。 */
function useNumericField({ field, value, prepare }: NumericField, percent = false) {
  const { numericInput, setNumericInput, saveNumeric, view } = useEditSession();
  const active = numericInput?.field === field ? numericInput : null;
  const original = percent ? Math.round(value * 100) : roundMs(value);
  const change = (text: string) => {
    if (!view) return;
    const next = roundMs(Number(text));
    setNumericInput({
      field, text, readout: active?.readout ?? view.readout,
      change: text && Number.isFinite(next) && next !== original ? prepare(percent ? next / 100 : next) : null,
    });
  };
  const commit = () => { if (active) void saveNumeric(); };
  // 换选中项或后退时，离开确认框会移走焦点。此时只由确认框决定保存还是放弃。
  const onBlur = () => {
    if (!document.querySelector('[role="alertdialog"]')) commit();
  };
  const cancel = () => { if (active) setNumericInput(null); };
  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Enter") commit();
    if (active && event.key === "Escape") {
      event.preventDefault();
      cancel();
    }
  };
  return { text: active?.text, change, commit, cancel, onBlur, onKeyDown, blocked: !!numericInput && !active };
}

/** 秒数输入：失焦或回车时与原值不同才提交。 */
function SecondsInput(props: NumericField & { min?: number; max?: number }) {
  const { value, label, disabled, min, max } = props;
  const input = useNumericField(props);
  return (
    <span className="relative block min-w-0">
      <Input
        type="number"
        inputMode="decimal"
        step={0.01}
        min={min}
        max={max}
        aria-label={label}
        disabled={disabled || input.blocked}
        value={input.text ?? value.toFixed(2)}
        onChange={(event) => input.change(event.target.value)}
        onBlur={input.onBlur}
        onKeyDown={input.onKeyDown}
        className="h-8 w-full rounded-lg max-md:min-h-[40px] border-border/80 bg-background/80 pr-5 pl-2 text-sm text-foreground tabular-nums [appearance:textfield] dark:bg-white/[0.04] [&::-webkit-inner-spin-button]:appearance-none [&::-webkit-outer-spin-button]:appearance-none"
      />
      <span aria-hidden className="pointer-events-none absolute inset-y-0 right-2 flex items-center text-xs text-muted-foreground">s</span>
    </span>
  );
}

/** 0–100% 滑杆：拖动或方向键只改显示，松手、回车或失焦时提交一次。 */
function PercentSlider(props: NumericField) {
  const input = useNumericField(props, true);
  const { t } = useTranslation("dashboard");
  const session = useEditSession();
  const [previous, setPrevious] = useState(1);
  const local = Number(input.text ?? Math.round(props.value * 100));
  const muted = local === 0;
  const toggle = () => {
    if (!muted) setPrevious(props.value);
    const { summary, operation } = props.prepare(muted ? previous : 0);
    void session.commit(summary, [operation]);
  };
  const mute = <Button size="icon-xs" variant="ghost" className="-mx-1.5 text-muted-foreground max-md:size-[40px]"
    aria-label={t(muted ? "edit_unmute" : "edit_mute")} disabled={props.disabled || !!session.numericInput} onClick={toggle}>
    {muted ? <VolumeX className="size-3.5" /> : <Volume2 className="size-3.5" />}
  </Button>;
  return (
    <Section label={props.label} icon={mute} detail={local + "%"}>
      <input
        type="range"
        min={0}
        max={100}
        value={local}
        aria-label={props.label}
        disabled={props.disabled || input.blocked}
        onPointerDown={(event) => {
          if (event.button === 0) input.change(event.currentTarget.value);
        }}
        onChange={(event) => input.change(event.currentTarget.value)}
        onPointerUp={input.commit}
        onPointerCancel={input.cancel}
        onKeyDown={input.onKeyDown}
        onBlur={input.onBlur}
        aria-valuetext={local + "%"}
        className="edit-volume focus-ring block h-5 w-full cursor-pointer appearance-none rounded-full disabled:cursor-not-allowed disabled:opacity-50"
        style={{ backgroundSize: local + "% 4px, 100% 4px" }}
      />
    </Section>
  );
}

function EditNarrationSection({ read, shot, clip, disabled }: {
  read: EpisodeScriptRead;
  shot: ShotFacts;
  clip: EditClip;
  disabled: boolean;
}) {
  const { t } = useTranslation("dashboard");
  const { mixed, canSpeak, setup, state, src, busy, queued, dirty, blocked, failure, generate } = useShotNarration(read, shot);
  const section = { label: t("narration_section"), icon: <AudioLines aria-hidden /> };
  if (mixed) return <Section {...section}><MixedSpeechAlert /></Section>;
  if (failure) return <Section {...section}><ShotEstimateFailure failure={failure} /></Section>;
  if (!src && (!canSpeak || setup === "loading" || (!busy && state?.status === "loading"))) return null;
  if (!src && setup !== "ready") return <Section {...section}><NarrationSetup mode={setup} surface="shot" /></Section>;

  const busyLabel = t(queued ? "narration_queued" : "narration_generating");
  const regenerate = src && setup === "ready" && (
    <Button size="xs" variant="ghost" disabled={disabled || blocked} onClick={() => void generate()}>
      {busy ? <Loader2 aria-hidden className="size-3 animate-spin" /> : <RotateCw aria-hidden className="size-3" />}
      {busy ? busyLabel : t("narration_regenerate_short")}
    </Button>
  );
  return (
    <Section {...section} detail={regenerate}>
      {src ? <NarrationPreview src={src} description={narrationText(read.kind, shot.row)} /> : (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-warn/25 bg-warn/8 py-2 pr-2 pl-3">
          <span role="status" className="inline-flex min-w-0 items-center gap-1.5 text-xs font-medium text-foreground/90">
            {busy ? <Loader2 aria-hidden className="size-3.5 shrink-0 animate-spin text-warn" />
              : <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-warn" />}
            {busy ? busyLabel : t("narration_missing_hint")}
          </span>
          <Button size="xs" variant={clip.status === "ready" ? "default" : "outline"} className="shrink-0 rounded-full"
            disabled={disabled || blocked} onClick={() => void generate()}>
            <AudioLines aria-hidden />{t("narration_generate_short")}
          </Button>
        </div>
      )}
      {dirty && <p className="text-xs text-muted-foreground">{t("narration_save_first")}</p>}
    </Section>
  );
}

function ClipFields({ clip, session }: { clip: EditClip; session: EditSession }) {
  const read = useEpisodeScript();
  const shot = read.shots.find(item => item.id === clip.unit_id);
  const flags = useShotEvaluations(session.project, clip.source_kind === "shot" ? session.episode : null);
  const clipEval = clip.source_kind === "shot" ? flags?.[clip.unit_id]?.find(item =>
    item.resource_type === clip.video_resource_type && item.version === clip.video_version) : undefined;
  const thumbnails = useThumbnails();
  const image = clip.media_type === "image" && session.view?.media.schedule.clips.find(item => item.clip_id === clip.id);
  const thumb = image && image.video_path
    ? API.getFileUrl(session.project, image.video_path, image.content_version_id, { width: 160 })
    : thumbnails.get(clip.unit_id ?? "");
  const { t } = useTranslation("dashboard");
  const canEdit = editable(session) && !session.subtitleInput;
  const readout = session.numericInput?.readout ?? session.view!.readout;
  const commit = (summary: string, operations: TimelineOperation[]) => void session.commit(summary, operations);
  const trim = clip.trim;
  const deleted = clip.status === "unit_deleted" || clip.status === "missing";
  const limit = clip.source_duration ?? undefined;
  const index = readout.clips.findIndex((item) => item.id === clip.id);
  const name = clipLabel(clip, index);
  const last = index === readout.clips.length - 1;
  const transition = clip.transition_to_next;
  const legacy = transition && !(EDIT_TRANSITIONS as readonly string[]).includes(transition.type) ? transition.type : null;
  const choices = ["none", ...EDIT_TRANSITIONS, ...(legacy ? [legacy] : [])];
  const carrier = readout.clips.find((item) => item.unit_id === clip.unit_id && item.carries_narration);
  const setTrim = (source_in: number, source_out: number) => ({
    summary: t("edit_summary_trim", { clip: name, in: formatSeconds(source_in), out: formatSeconds(source_out) }),
    operation: { op: "set_trim" as const, clip: clip.id, trim: { source_in, source_out } },
  });
  const change = session.numericInput?.change?.operation;
  const range = change?.op === "set_trim" ? change.trim : trim;
  const hold = change?.op === "set_hold" ? change.hold : clip.hold;
  const duration = (range ? range.source_out - range.source_in : clip.duration - clip.hold) + hold;
  return (
    <div className="flex flex-col gap-3.5" data-testid="edit-clip-inspector">
      <div className="flex items-center gap-3">
        <div className="surface-well grid aspect-video w-20 shrink-0 place-items-center overflow-hidden rounded-lg ring-1 ring-border/50">
          {thumb ? <img className="size-full object-cover" src={thumb} alt="" /> : <ImageOff aria-hidden className="size-4 text-muted-foreground" />}
        </div>
        <div className="min-w-0 flex-1 space-y-1 tabular-nums">
          {trim && <p className="text-sm font-medium">{seconds(trim.source_in)} – {seconds(trim.source_out)}</p>}
          <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            {t("edit_view_source_length", { duration: formatSeconds(clip.duration) })}
            {clip.video_version != null && <span className="font-mono">v{clip.video_version}</span>}
            <MediaScoreBadge evaluation={clipEval} />
            {clip.status !== "ready" && <span className="rounded-md bg-warn/10 px-1.5 py-0.5 text-warn">{t(`edit_clip_status_${clip.status}`)}</span>}
          </div>
        </div>
      </div>
      {clip.status === "missing" && <RebindMaterial clip={clip.id} audio={false} disabled={!canEdit} />}
      {clip.media_type === "image" && trim ? (
        <Section label={t("edit_duration")} icon={<Scissors aria-hidden />}>
          <SecondsInput field="out" label={t("edit_duration")} value={trim.source_out} min={0.1} max={60}
            disabled={!canEdit || deleted} prepare={(next) => setTrim(0, next)} />
        </Section>
      ) : <>
      <Section label={t("edit_trim")} icon={<Scissors aria-hidden />} detail={duration >= 0 ? seconds(duration) : "—"}>
        {clip.status === "range_unknown" ? <p className="text-xs text-warn">{t("edit_clip_range_unknown_hint")}</p> : null}
        <div className="grid grid-cols-3 gap-2 text-xs text-muted-foreground">
          {!deleted && <>
            <label className="grid min-w-0 gap-1">{t("edit_field_in")}
              <SecondsInput
                field="in"
                label={t("edit_field_in")}
                value={trim?.source_in ?? 0}
                min={0}
                disabled={!canEdit}
                prepare={(next) => setTrim(next, trim?.source_out ?? Math.max(next + 1, limit ?? next + 1))}
              />
            </label>
            <label className="grid min-w-0 gap-1">{t("edit_field_out")}
              <SecondsInput
                field="out"
                label={t("edit_field_out")}
                value={trim?.source_out ?? limit ?? 0}
                max={limit}
                disabled={!canEdit}
                prepare={(next) => setTrim(trim?.source_in ?? 0, next)}
              />
            </label>
          </>}
          <label className="grid min-w-0 gap-1">{t("edit_view_field_hold")}
            <SecondsInput
              field="hold"
              label={t("edit_view_field_hold")}
              value={clip.hold}
              min={0}
              max={10}
              disabled={!canEdit}
              prepare={(hold) => ({
                summary: t("edit_summary_hold", { clip: name, hold: formatSeconds(hold) }),
                operation: { op: "set_hold", clip: clip.id, hold },
              })}
            />
          </label>
        </div>
      </Section>
      <PercentSlider
        field="volume"
        label={t("edit_field_volume")}
        value={clip.source_volume}
        disabled={!canEdit}
        prepare={(volume) => ({
          summary: t("edit_volume_summary", { clip: name, volume: Math.round(volume * 100) }),
          operation: { op: "set_volume", clip: clip.id, volume },
        })}
      />
      </>}
      {!last && (
        <Section label={t("edit_view_field_transition")} icon={<Blend aria-hidden />}>
          <div className="flex items-center gap-2">
            <Select<string>
              value={transition?.type ?? "none"}
              disabled={!canEdit}
              onValueChange={(type) => {
                if (!type || type === (transition?.type ?? "none") || type === legacy) return;
                commit(t("edit_summary_transition", { clip: name }), [
                  {
                    op: "set_transition",
                    clip: clip.id,
                    transition: type === "none" ? null : { type: type as (typeof EDIT_TRANSITIONS)[number], duration: transition?.duration ?? 0.5 },
                  },
                ]);
              }}
              items={choices.map((value) => ({ value, label: value === "none" ? t("edit_view_transition_none") : t(`edit_transition_${value}`, { defaultValue: value }) }))}
            >
              <SelectTrigger aria-label={t("edit_view_field_transition")} className="w-auto min-w-0 flex-1">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {choices.map((value) => (
                  <SelectItem key={value} value={value} disabled={value === legacy}>
                    {value === "none" ? t("edit_view_transition_none") : t(`edit_transition_${value}`, { defaultValue: value })}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {transition && !legacy ? (
              <div className="w-20 shrink-0">
                <SecondsInput
                  field="transition_duration"
                  label={t("edit_field_transition_duration")}
                  value={transition.duration}
                  min={0.1}
                  max={2}
                  disabled={!canEdit}
                  prepare={(duration) => ({
                    summary: t("edit_summary_transition", { clip: name }),
                    operation: { op: "set_transition", clip: clip.id, transition: { type: transition.type as (typeof EDIT_TRANSITIONS)[number], duration } },
                  })}
                />
              </div>
            ) : null}
          </div>
          {legacy && <p className="text-xs text-muted-foreground">{t("edit_transition_legacy")}</p>}
        </Section>
      )}
      {shot && !deleted && clip.carries_narration && (narrationText(read.kind, shot.row) || narrationPath(shot.row)) && (
        <EditNarrationSection read={read} shot={shot} clip={clip} disabled={session.exportRevision === null || !!session.prompt} />
      )}
      {!!clip.subtitles?.length && <Section label={t("edit_view_track_subtitles")} icon={<Captions aria-hidden />}
        detail={<span className="rounded-md bg-muted px-1.5 py-0.5">{clip.subtitles.length}</span>}>
        {clip.subtitles.map((line) => {
          const cue = session.view?.media.schedule.subtitles.find((item) => item.clip_id === clip.id && item.sentence === line.index);
          return <SubtitleFields key={line.index} clipId={clip.id} index={line.index} source={line.source}
            timestamp={timecode(cue ? cue.start_us / 1e6 : clip.start)} session={session} />;
        })}
      </Section>}
      {carrier && carrier.id !== clip.id ? (
        <Button
          size="sm"
          variant="outline"
          disabled={!canEdit}
          onClick={() => commit(t("edit_summary_narration", { clip: name }), [{ op: "place_narration", clip: clip.id }])}
        >
          {t("edit_place_narration", { from: clipLabel(carrier) })}
        </Button>
      ) : null}
    </div>
  );
}

function AudioFields({ item, session }: { item: AudioClip; session: EditSession }) {
  const { t } = useTranslation("dashboard");
  const canEdit = editable(session);
  const name = item.name || t("edit_audio");
  const set = (patch: Omit<Extract<TimelineOperation, { op: "update_audio" }>, "op" | "clip">) => ({
    summary: t("edit_summary_audio", { clip: name }),
    operation: { op: "update_audio" as const, clip: item.id, ...patch },
  });
  return (
    <div className="flex flex-col gap-3.5" data-testid="edit-audio-inspector">
      {item.status === "missing" && <RebindMaterial clip={item.id} audio disabled={!canEdit} />}
      <AudioRoleSelect value={item.role} disabled={!canEdit || item.status === "missing"} onChange={(role) => {
        const { summary, operation } = set({ role });
        void session.commit(summary, [operation]);
      }} />
      <Section label={t("edit_trim")} icon={<Scissors aria-hidden />} detail={seconds(item.source_out - item.source_in)}>
        <div className="grid grid-cols-2 gap-2 text-xs text-muted-foreground">
          {(["start", "in", "out", "fade_in", "fade_out"] as const).map((field) => {
            const key = field === "in" ? "source_in" : field === "out" ? "source_out" : field;
            const label = t(`edit_field_${field}`);
            return <label key={field} className={cn("grid min-w-0 gap-1", field === "start" && "col-span-2")}>
              {label}
              <SecondsInput field={field} label={label} value={item[key]} min={0} disabled={!canEdit || item.status === "missing"}
                prepare={(next) => set(key === "source_in" || key === "source_out"
                  ? { trim: { source_in: item.source_in, source_out: item.source_out, [key]: next } }
                  : { [key]: next })} />
            </label>;
          })}
        </div>
      </Section>
      <PercentSlider field="volume" label={t("edit_field_volume")} value={item.volume} disabled={!canEdit || item.status === "missing"} prepare={(volume) => set({ volume })} />
      <Button
        size="sm"
        variant="destructive"
        className="self-start"
        disabled={!canEdit}
        onClick={() => void session.commit(t("edit_summary_delete", { clip: name }), [{ op: "delete_audio", clip: item.id }])}
      >
        <Trash2 aria-hidden />
        {t("edit_view_menu_delete")}
      </Button>
    </div>
  );
}

function SubtitleFields({ clipId, index, source: original, session, timestamp }: { timestamp?: string; clipId: string; index: number; source: string; session: EditSession }) {
  const { t } = useTranslation("dashboard");
  const { draft, typeSubtitle, saveSubtitle } = session;
  const input = session.subtitleInput;
  const subtitleInput = input?.clip === clipId && input.index === index ? input : null;
  const clip = session.view?.readout.clips.find((item) => item.id === clipId);
  const line = clip?.subtitles?.find((item) => item.index === index);
  const drafted = draft?.operations.find(
    (operation): operation is Extract<TimelineOperation, { op: "set_subtitle" }> =>
      operation.op === "set_subtitle" && operation.clip === clipId && operation.index === index,
  );
  const source = drafted?.source ?? subtitleInput?.source ?? line?.source ?? original;
  const text = drafted ? drafted.text ?? source : subtitleInput?.text ?? line?.text ?? source;
  const name = clip ? clipLabel(clip) : t("common:deleted");
  const canEdit = editable(session) && !session.numericInput && (!input || !!subtitleInput) && (!!line || !!subtitleInput);
  const change = (next: string) => typeSubtitle(clipId, index, source, next === line?.text ? null : next);
  const revert = () => session.commit(t("edit_summary_subtitle", { clip: name, n: index + 1 }), [
    { op: "set_subtitle", clip: clipId, index, source, text: null },
  ]);

  const save = <Button size={timestamp ? "xs" : "sm"} disabled={!canEdit || !subtitleInput?.text.trim()} onClick={() => void saveSubtitle()}>
    {t("common:save")}
  </Button>;
  const editor = <Textarea className="min-h-14 border-border/60 bg-background/80 py-1.5 leading-relaxed dark:bg-white/[0.04]"
    aria-label={timestamp ? t("edit_subtitle_text") + " · " + timestamp : t("edit_subtitle_text")}
    value={text} disabled={!canEdit} maxLength={200} rows={2}
    onChange={(event) => change(event.target.value)} />;
  if (timestamp) return <div className="space-y-1.5 rounded-xl border border-border/60 bg-muted/30 p-2.5">
    <div className="flex h-6 items-center justify-between max-md:h-[40px]">
      <span className="rounded-md bg-muted px-1.5 py-0.5 font-mono text-xs text-subtle-foreground">{timestamp}</span>
      {subtitleInput && save}
    </div>
    {editor}
  </div>;
  return (
    <div className="flex flex-col gap-3" data-testid="edit-subtitle-inspector">
      <div className="grid gap-1 text-sm">
        <span className="text-muted-foreground">{t("edit_subtitle_source")}</span>
        <p className="surface-well rounded-xl p-2.5 leading-relaxed wrap-anywhere">{source}</p>
      </div>
      <label className="grid gap-1 text-sm">
        <span className="text-muted-foreground">{t("edit_subtitle_text")}</span>
        {editor}
      </label>
      <p className="text-xs text-muted-foreground">{t("edit_subtitle_hint")}</p>
      <div className="flex flex-wrap gap-2">
        {save}
        {line && line.text !== source ? (
          <Button size="sm" variant="outline" disabled={!canEdit || !!subtitleInput} onClick={() => void revert()}>
            {t("edit_subtitle_revert")}
          </Button>
        ) : null}
      </div>
    </div>
  );
}
