import { useState, type KeyboardEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { Pencil, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { EDIT_TRANSITIONS, type EditBgmClip, type EditClip, type TimelineOperation } from "@/types/edit-timeline";
import { useStudioGlassReduced } from "@/studio-glass";
import { roundMs } from "./edit-operations";
import { useEditSession, type EditSession } from "./edit-session";
import { IssueList } from "./EditIssues";
import { isDirty, isShotDraftPending, shotDraftKey, useShotDrafts } from "../shots/shot-draft";
import { useEpisodeScript } from "../shots/episode-shots";
import { GenerateButton } from "../shots/ShotInspector";
import { useThumbnails } from "./TrackClipVideo";
import { clipLabel, formatSeconds, timecode } from "./timeline-format";

/**
 * 剪辑检查器：按选中对象编辑片段、BGM 或一句字幕；每次改动单独提交一次。
 * 输入框不随修订重建：没在输入时显示最新已保存值，输入中的内容不被其他窗口的保存刷掉。
 */
export function EditInspector() {
  const session = useEditSession();
  const { selection } = session;
  const clip = selection?.kind === "clip" ? session.view?.readout.clips.find((c) => c.id === selection.id) : undefined;
  return <>
    <div className="relative min-h-0 flex-1 overflow-y-auto p-3"><InspectorContent /></div>
    <GenerationPanel clip={clip?.status === "ready" ? undefined : clip} />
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
      <div className="min-h-0 overflow-y-auto">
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
  const draft = useShotDrafts((s) => s.drafts[shotDraftKey({ project: session.project, episode: session.episode, id: clip.unit_id })]);
  const dirty = isDirty(draft) || isShotDraftPending(draft);
  const needsImage = shot && !shot.reference && !shot.image;
  const reason = t(`edit_view_issue_${clip.status}`, { clip: clipLabel(clip), missing: clip.missing });
  const blocked = session.exportRevision === null || read.revision === null || clip.status === "unit_deleted";
  // 换镜重新估价时，为两行提示和生成操作留位，避免报价返回前面板短暂收缩。
  return <footer className={cn("space-y-2 border-t p-3 text-xs", shot && !blocked && "min-h-28")}>
    <p className="text-warn">{reason}</p>
    {needsImage && <p>{t("shots_video_needs_image")}</p>}
    {dirty && <p>{t("shots_unsaved")}</p>}
    {session.exportRevision === null && <p>{t("edit_draft_leave_title")}</p>}
    {shot && !blocked &&
      <GenerateButton resource={needsImage ? "storyboard" : shot.reference ? "reference_video" : "video"}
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
  const bgm = selection?.kind === "bgm" ? readout.bgm.find((item) => item.id === selection.id) : undefined;
  if (clip) return <ClipFields key={clip.id} clip={clip} session={session} />;
  if (bgm) return <BgmFields key={bgm.id} item={bgm} session={session} />;
  if (selection?.kind === "subtitle") {
    const { clipId, index, source } = selection;
    return <SubtitleFields key={`${clipId}:${index}`} clipId={clipId} index={index} source={source} session={session} />;
  }
  const labels = new Map(view.readout.clips.map((clip, index) => [clip.id, clipLabel(clip, index)]));
  for (const track of view.readout.bgm) labels.set(track.id, track.name || t("edit_track_music"));
  return (
    <div className="flex flex-col gap-3">
      <p className="text-xs text-muted-foreground">
        {t("edit_inspector_summary", { count: view.readout.clips.length, duration: formatSeconds(view.readout.duration), revision: view.readout.revision })}
      </p>
      <IssueList
        issues={view.readout.issues}
        labels={labels}
        onSelectClip={(id) => session.select({ kind: view.readout.bgm.some((item) => item.id === id) ? "bgm" : "clip", id })}
      />
    </div>
  );
}

function editable(session: EditSession) {
  return !session.readOnly && !session.saving && !session.draft;
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[5.5rem_minmax(0,1fr)] items-center gap-2 text-sm">
      <span className="text-muted-foreground">{label}</span>
      <div className="flex min-w-0 items-center gap-1">{children}</div>
    </div>
  );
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
    <Input
      type="number"
      inputMode="decimal"
      step={0.01}
      min={min}
      max={max}
      aria-label={label}
      disabled={disabled || input.blocked}
      value={input.text ?? formatSeconds(value)}
      onChange={(event) => input.change(event.target.value)}
      onBlur={input.onBlur}
      onKeyDown={input.onKeyDown}
      className="h-7 w-20 min-w-0 max-w-full px-1.5 text-xs text-foreground tabular-nums"
    />
  );
}

/** 0–100% 滑杆：拖动或方向键只改显示，松手、回车或失焦时提交一次。 */
function PercentSlider(props: NumericField) {
  const input = useNumericField(props, true);
  const local = input.text ?? Math.round(props.value * 100);
  return (
    <>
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
        className="min-w-0 flex-1 accent-primary"
      />
      <span className="w-10 text-right text-xs tabular-nums">{local}%</span>
    </>
  );
}

function ClipFields({ clip, session }: { clip: EditClip; session: EditSession }) {
  const thumb = useThumbnails().get(clip.unit_id);
  const { t } = useTranslation("dashboard");
  const canEdit = editable(session) && !session.subtitleInput;
  const readout = session.numericInput?.readout ?? session.view!.readout;
  const commit = (summary: string, operations: TimelineOperation[]) => void session.commit(summary, operations);
  const trim = clip.trim;
  const deleted = clip.status === "unit_deleted";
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
  return (
    <div className="flex flex-col gap-3" data-testid="edit-clip-inspector">
      <div className="flex items-center gap-2">
        {thumb && <img className="aspect-video w-14 shrink-0 rounded-md object-cover" src={thumb} alt="" />}
        <div className="min-w-0 flex-1 wrap-anywhere">
          <p className="text-sm font-medium tabular-nums">{name}</p>
          <p className="text-xs text-muted-foreground">
            {t("edit_view_source_length", { duration: formatSeconds(clip.duration) })}
            {clip.status !== "ready" && <span className="text-warn"> · {t(`edit_clip_status_${clip.status}`)}</span>}
          </p>
        </div>
        {!deleted && <Button size="xs" variant="ghost" disabled={session.exportRevision === null}
          onClick={() => session.setPrompt(clip.unit_id)}><Pencil aria-hidden />{t("edit_prompt")}</Button>}
      </div>
      <section className="space-y-3 rounded-xl bg-muted/45 p-2.5">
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
        <Field label={t("edit_field_volume")}>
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
        </Field>
        {last ? null : (
          <Field label={t("edit_view_field_transition")}>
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
              <SelectTrigger size="sm" aria-label={t("edit_view_field_transition")} className="w-auto min-w-0 flex-1">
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
            ) : null}
          </Field>
        )}
        {legacy ? <p className="text-xs text-muted-foreground">{t("edit_transition_legacy")}</p> : null}
      </section>
      {!!clip.subtitles?.length && <section className="space-y-1.5">
        <h3 className="text-xs font-medium text-muted-foreground">{t("edit_view_track_subtitles")}</h3>
        <div className="max-h-52 space-y-2 overflow-y-auto p-0.5">
          {clip.subtitles.map((line) => {
            const cue = session.view?.media.schedule.subtitles.find((item) => item.clip_id === clip.id && item.sentence === line.index);
            return <SubtitleFields key={line.index} clipId={clip.id} index={line.index} source={line.source}
              timestamp={timecode(cue ? cue.start_us / 1e6 : clip.start)} session={session} />;
          })}
        </div>
      </section>}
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

function BgmFields({ item, session }: { item: EditBgmClip; session: EditSession }) {
  const { t } = useTranslation("dashboard");
  const canEdit = editable(session);
  const name = item.name || t("edit_track_music");
  const set = (patch: Omit<Extract<TimelineOperation, { op: "set_bgm" }>, "op" | "clip">) => ({
    summary: t("edit_summary_bgm", { clip: name }),
    operation: { op: "set_bgm" as const, clip: item.id, ...patch },
  });
  return (
    <div className="flex flex-col gap-3" data-testid="edit-bgm-inspector">
      <p className="text-sm font-medium">{name} · {timecode(item.start)}</p>
      <Field label={t("edit_field_start")}>
        <SecondsInput field="start" label={t("edit_field_start")} value={item.start} min={0} disabled={!canEdit} prepare={(start) => set({ start })} />
      </Field>
      <Field label={t("edit_field_in")}>
        <SecondsInput field="in" label={t("edit_field_in")} value={item.source_in} min={0} disabled={!canEdit} prepare={(source_in) => set({ source_in })} />
      </Field>
      <Field label={t("edit_field_out")}>
        <SecondsInput field="out" label={t("edit_field_out")} value={item.source_out} min={0} disabled={!canEdit} prepare={(source_out) => set({ source_out })} />
      </Field>
      <Field label={t("edit_field_volume")}>
        <PercentSlider field="volume" label={t("edit_field_volume")} value={item.volume} disabled={!canEdit} prepare={(volume) => set({ volume })} />
      </Field>
      <Field label={t("edit_field_fade_in")}>
        <SecondsInput field="fade_in" label={t("edit_field_fade_in")} value={item.fade_in} min={0} disabled={!canEdit} prepare={(fade_in) => set({ fade_in })} />
      </Field>
      <Field label={t("edit_field_fade_out")}>
        <SecondsInput field="fade_out" label={t("edit_field_fade_out")} value={item.fade_out} min={0} disabled={!canEdit} prepare={(fade_out) => set({ fade_out })} />
      </Field>
      <Button
        size="sm"
        variant="outline"
        className="self-start"
        disabled={!canEdit}
        onClick={() => void session.commit(t("edit_summary_delete", { clip: name }), [{ op: "delete_bgm", clip: item.id }])}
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

  const save = <Button size="sm" disabled={!canEdit || !subtitleInput?.text.trim()} onClick={() => void saveSubtitle()}>
    {t("common:save")}
  </Button>;
  const editor = <Textarea className={timestamp ? "min-h-8 py-1 text-xs leading-relaxed" : undefined}
    aria-label={timestamp ? t("edit_subtitle_text") + " · " + timestamp : t("edit_subtitle_text")}
    value={text} disabled={!canEdit} maxLength={200} rows={timestamp ? 1 : 2}
    onChange={(event) => change(event.target.value)} />;
  if (timestamp) return <div className="flex items-start gap-2">
    <span className="pt-1.5 text-xs text-muted-foreground tabular-nums">{timestamp}</span>
    <div className="min-w-0 flex-1">{editor}</div>
    {subtitleInput && save}
  </div>;
  return (
    <div className="flex flex-col gap-3" data-testid="edit-subtitle-inspector">
      <p className="text-sm font-medium">{t("edit_subtitle_title", { clip: name, n: index + 1 })}</p>
      <div className="grid gap-1 text-sm">
        <span className="text-muted-foreground">{t("edit_subtitle_source")}</span>
        <p className="rounded-md bg-muted px-2 py-1">{source}</p>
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
