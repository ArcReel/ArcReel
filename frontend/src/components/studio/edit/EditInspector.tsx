import { useEffect, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Scissors, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { Textarea } from "@/components/ui/textarea";
import { EDIT_TRANSITIONS, type EditBgmClip, type EditClip, type TimelineOperation } from "@/types/edit-timeline";
import { canSplit, roundMs, splitOperations } from "./edit-operations";
import { INSPECTOR_SCOPE, useEditSession, type EditSession } from "./edit-session";
import { IssueList } from "./EditIssues";
import { formatSeconds } from "./timeline-format";

/**
 * 剪辑检查器：按选中对象编辑片段、BGM 或一句字幕；每次改动单独提交一次。
 * 输入框不随修订重建：没在输入时显示最新已保存值，输入中的内容不被其他窗口的保存刷掉。
 */
export function EditInspector() {
  const { t } = useTranslation("dashboard");
  const session = useEditSession();
  const { view, selection } = session;
  if (!view) return <p className="text-sm text-muted-foreground">{t("edit_view_loading")}</p>;
  const clip = selection?.kind === "clip" ? view.readout.clips.find((item) => item.id === selection.id) : undefined;
  const bgm = selection?.kind === "bgm" ? view.readout.bgm.find((item) => item.id === selection.id) : undefined;
  if (clip) return <ClipFields key={clip.id} clip={clip} session={session} />;
  if (bgm) return <BgmFields key={bgm.id} item={bgm} session={session} />;
  if (selection?.kind === "subtitle") {
    const { clipId, index, source } = selection;
    return <SubtitleFields key={`${clipId}:${index}`} clipId={clipId} index={index} source={source} session={session} />;
  }
  const clipIds = new Set(view.readout.clips.map((item) => item.id));
  return (
    <div className="flex flex-col gap-3">
      <p className="text-xs text-muted-foreground">
        {t("edit_inspector_summary", { count: view.readout.clips.length, duration: formatSeconds(view.readout.duration), revision: view.readout.revision })}
      </p>
      <IssueList
        issues={view.readout.issues}
        clipIds={clipIds}
        unitLabel={(unit) => unit}
        onSelectClip={(id) => session.select({ kind: "clip", id })}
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

/** 秒数输入：失焦或回车时与原值不同才提交。 */
function SecondsInput({ value, label, disabled, min, max, onCommit }: {
  value: number;
  label: string;
  disabled: boolean;
  min?: number;
  max?: number;
  onCommit: (value: number) => void;
}) {
  const [typed, setTyped] = useState<string | null>(null);
  const commit = () => {
    if (typed === null) return;
    const next = Number(typed);
    setTyped(null);
    if (Number.isFinite(next) && roundMs(next) !== roundMs(value)) onCommit(roundMs(next));
  };
  return (
    <Input
      type="number"
      inputMode="decimal"
      step={0.01}
      min={min}
      max={max}
      aria-label={label}
      disabled={disabled}
      value={typed ?? formatSeconds(value)}
      onChange={(event) => setTyped(event.target.value)}
      onBlur={commit}
      onKeyDown={(event) => {
        if (event.key === "Enter") commit();
      }}
      className="h-7 w-24 text-xs tabular-nums"
    />
  );
}

/** 0–100% 滑杆：拖动或方向键只改显示，松手、回车或失焦时提交一次。 */
function PercentSlider({ value, label, disabled, onCommit }: { value: number; label: string; disabled: boolean; onCommit: (value: number) => void }) {
  const [moved, setMoved] = useState<number | null>(null);
  const local = moved ?? Math.round(value * 100);
  const commit = () => {
    if (moved === null) return;
    setMoved(null);
    if (moved !== Math.round(value * 100)) onCommit(moved / 100);
  };
  return (
    <>
      <input
        type="range"
        min={0}
        max={100}
        value={local}
        aria-label={label}
        disabled={disabled}
        onChange={(event) => setMoved(event.currentTarget.valueAsNumber)}
        onPointerUp={commit}
        onKeyUp={(event) => {
          if (event.key === "Enter") commit();
        }}
        onBlur={commit}
        className="min-w-0 flex-1 accent-primary"
      />
      <span className="w-10 text-right text-xs tabular-nums">{local}%</span>
    </>
  );
}

function ClipFields({ clip, session }: { clip: EditClip; session: EditSession }) {
  const { t } = useTranslation("dashboard");
  const canEdit = editable(session);
  const readout = session.view!.readout;
  const commit = (summary: string, operations: TimelineOperation[]) => void session.commit(summary, operations);
  const trim = clip.trim;
  const deleted = clip.status === "unit_deleted";
  const limit = clip.source_duration ?? undefined;
  const index = readout.clips.findIndex((item) => item.id === clip.id);
  const last = index === readout.clips.length - 1;
  const transition = clip.transition_to_next;
  const legacy = transition && !(EDIT_TRANSITIONS as readonly string[]).includes(transition.type) ? transition.type : null;
  const choices = ["none", ...EDIT_TRANSITIONS, ...(legacy ? [legacy] : [])];
  const carrier = readout.clips.find((item) => item.unit_id === clip.unit_id && item.carries_narration);
  const setTrim = (source_in: number, source_out: number) =>
    commit(t("edit_summary_trim", { clip: clip.id, in: formatSeconds(source_in), out: formatSeconds(source_out) }), [
      { op: "set_trim", clip: clip.id, trim: { source_in, source_out } },
    ]);
  return (
    <div className="flex flex-col gap-3" data-testid="edit-clip-inspector">
      <div>
        <p className="text-sm font-medium">{clip.id} · {clip.unit_id}</p>
        <p className="text-xs text-muted-foreground">
          {t(`edit_clip_status_${clip.status}`)} · {formatSeconds(clip.start)}–{formatSeconds(clip.start + clip.duration)}s
          {clip.missing ? ` · ${t("edit_clip_missing", { seconds: formatSeconds(clip.missing) })}` : ""}
        </p>
      </div>
      {clip.status === "range_unknown" ? <p className="text-xs text-warn">{t("edit_clip_range_unknown_hint")}</p> : null}
      {deleted ? null : (
        <>
          <Field label={t("edit_field_in")}>
            <SecondsInput
              label={t("edit_field_in")}
              value={trim?.source_in ?? 0}
              min={0}
              disabled={!canEdit}
              onCommit={(next) => setTrim(next, trim?.source_out ?? Math.max(next + 1, limit ?? next + 1))}
            />
          </Field>
          <Field label={t("edit_field_out")}>
            <SecondsInput
              label={t("edit_field_out")}
              value={trim?.source_out ?? limit ?? 0}
              max={limit}
              disabled={!canEdit}
              onCommit={(next) => setTrim(trim?.source_in ?? 0, next)}
            />
            {limit !== undefined ? <span className="text-xs text-muted-foreground">{t("edit_view_source_length", { duration: formatSeconds(limit) })}</span> : null}
          </Field>
        </>
      )}
      <Field label={t("edit_view_field_hold")}>
        <SecondsInput
          label={t("edit_view_field_hold")}
          value={clip.hold}
          min={0}
          max={10}
          disabled={!canEdit}
          onCommit={(hold) => commit(t("edit_summary_hold", { clip: clip.id, hold: formatSeconds(hold) }), [{ op: "set_hold", clip: clip.id, hold }])}
        />
      </Field>
      <Field label={t("edit_field_volume")}>
        <PercentSlider
          label={t("edit_field_volume")}
          value={clip.source_volume}
          disabled={!canEdit}
          onCommit={(volume) => commit(t("edit_volume_summary", { clip: clip.id, volume: Math.round(volume * 100) }), [{ op: "set_volume", clip: clip.id, volume }])}
        />
      </Field>
      {last ? null : (
        <Field label={t("edit_view_field_transition")}>
          <Select<string>
            value={transition?.type ?? "none"}
            disabled={!canEdit}
            onValueChange={(type) => {
              if (!type || type === (transition?.type ?? "none") || type === legacy) return;
              commit(t("edit_summary_transition", { clip: clip.id }), [
                {
                  op: "set_transition",
                  clip: clip.id,
                  transition: type === "none" ? null : { type: type as (typeof EDIT_TRANSITIONS)[number], duration: transition?.duration ?? 0.5 },
                },
              ]);
            }}
            items={choices.map((value) => ({ value, label: value === "none" ? t("edit_view_transition_none") : t(`edit_transition_${value}`, { defaultValue: value }) }))}
          >
            <SelectTrigger size="sm" aria-label={t("edit_view_field_transition")} className="w-auto max-w-full min-w-28">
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
              label={t("edit_field_transition_duration")}
              value={transition.duration}
              min={0.1}
              max={2}
              disabled={!canEdit}
              onCommit={(duration) =>
                commit(t("edit_summary_transition", { clip: clip.id }), [
                  { op: "set_transition", clip: clip.id, transition: { type: transition.type as (typeof EDIT_TRANSITIONS)[number], duration } },
                ])
              }
            />
          ) : null}
        </Field>
      )}
      {legacy ? <p className="text-xs text-muted-foreground">{t("edit_transition_legacy")}</p> : null}
      {carrier && carrier.id !== clip.id ? (
        <Button
          size="sm"
          variant="outline"
          disabled={!canEdit}
          onClick={() => commit(t("edit_summary_narration", { clip: clip.id }), [{ op: "place_narration", clip: clip.id }])}
        >
          {t("edit_place_narration", { from: carrier.id })}
        </Button>
      ) : null}
      <div className="flex flex-wrap gap-2">
        <Button
          size="sm"
          variant="outline"
          disabled={!canEdit || !trim || clip.status !== "ready"}
          title={t("edit_split_hint")}
          onClick={() => {
            const at = session.playhead();
            if (!canSplit(clip, at)) return session.select({ kind: "clip", id: clip.id });
            commit(t("edit_summary_split", { clip: clip.id }), splitOperations(clip, at));
          }}
        >
          <Scissors aria-hidden />
          {t("edit_split")}
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={!canEdit}
          onClick={() => commit(t("edit_summary_delete", { clip: clip.id }), [{ op: "delete", clip: clip.id }])}
        >
          <Trash2 aria-hidden />
          {t("edit_view_menu_delete")}
        </Button>
      </div>
    </div>
  );
}

function BgmFields({ item, session }: { item: EditBgmClip; session: EditSession }) {
  const { t } = useTranslation("dashboard");
  const canEdit = editable(session);
  const set = (patch: Omit<Extract<TimelineOperation, { op: "set_bgm" }>, "op" | "clip">) =>
    void session.commit(t("edit_summary_bgm", { clip: item.id }), [{ op: "set_bgm", clip: item.id, ...patch }]);
  return (
    <div className="flex flex-col gap-3" data-testid="edit-bgm-inspector">
      <p className="text-sm font-medium">{item.id} · {item.name ?? item.bgm_id}</p>
      <Field label={t("edit_field_start")}>
        <SecondsInput label={t("edit_field_start")} value={item.start} min={0} disabled={!canEdit} onCommit={(start) => set({ start })} />
      </Field>
      <Field label={t("edit_field_in")}>
        <SecondsInput label={t("edit_field_in")} value={item.source_in} min={0} disabled={!canEdit} onCommit={(source_in) => set({ source_in })} />
      </Field>
      <Field label={t("edit_field_out")}>
        <SecondsInput label={t("edit_field_out")} value={item.source_out} min={0} disabled={!canEdit} onCommit={(source_out) => set({ source_out })} />
      </Field>
      <Field label={t("edit_field_volume")}>
        <PercentSlider label={t("edit_field_volume")} value={item.volume} disabled={!canEdit} onCommit={(volume) => set({ volume })} />
      </Field>
      <Field label={t("edit_field_fade_in")}>
        <SecondsInput label={t("edit_field_fade_in")} value={item.fade_in} min={0} disabled={!canEdit} onCommit={(fade_in) => set({ fade_in })} />
      </Field>
      <Field label={t("edit_field_fade_out")}>
        <SecondsInput label={t("edit_field_fade_out")} value={item.fade_out} min={0} disabled={!canEdit} onCommit={(fade_out) => set({ fade_out })} />
      </Field>
      <Button
        size="sm"
        variant="outline"
        className="self-start"
        disabled={!canEdit}
        onClick={() => void session.commit(t("edit_summary_delete", { clip: item.id }), [{ op: "delete_bgm", clip: item.id }])}
      >
        <Trash2 aria-hidden />
        {t("edit_view_menu_delete")}
      </Button>
    </div>
  );
}

function SubtitleFields({ clipId, index, source, session }: { clipId: string; index: number; source: string; session: EditSession }) {
  const { t } = useTranslation("dashboard");
  const { commit, draft, saving, setUnsavedInput } = session;
  const canEdit = editable(session);
  const clip = session.view?.readout.clips.find((item) => item.id === clipId);
  const saved = clip?.subtitles?.find((line) => line.index === index)?.text ?? source;
  // 保存冲突后整批进了草稿：输入交给草稿，显示草稿里的文字，在草稿横幅里重做或放弃
  const drafted = draft?.operations.find(
    (operation): operation is Extract<TimelineOperation, { op: "set_subtitle" }> =>
      operation.op === "set_subtitle" && operation.clip === clipId && operation.index === index,
  );
  const [typed, setTyped] = useState<string | null>(null);
  if (drafted && typed !== null) setTyped(null);
  const text = drafted ? drafted.text ?? source : typed ?? saved;
  const trimmed = text.trim();
  const dirty = typed !== null && typed.trim() !== saved;

  const save = async (next: string | null) => {
    const ok = await commit(t("edit_summary_subtitle", { clip: clipId, n: index + 1 }), [
      { op: "set_subtitle", clip: clipId, index, source, text: next },
    ]);
    if (ok) setTyped(null);
    return ok;
  };
  const saveTyped = () => (typed?.trim() ? save(typed.trim()) : Promise.resolve(false));
  const discard = () => setTyped(null);
  useLeaveGuard({ scope: INSPECTOR_SCOPE, dirty, saving, save: saveTyped, discard, title: t("edit_subtitle_leave_title") });
  useEffect(() => setUnsavedInput(dirty), [dirty, setUnsavedInput]);
  useEffect(() => () => setUnsavedInput(false), [setUnsavedInput]);

  return (
    <div className="flex flex-col gap-3" data-testid="edit-subtitle-inspector">
      <p className="text-sm font-medium">{t("edit_subtitle_title", { clip: clipId, n: index + 1, unit: clip?.unit_id ?? "" })}</p>
      <div className="grid gap-1 text-sm">
        <span className="text-muted-foreground">{t("edit_subtitle_source")}</span>
        <p className="rounded-md bg-muted px-2 py-1">{source}</p>
      </div>
      <label className="grid gap-1 text-sm">
        <span className="text-muted-foreground">{t("edit_subtitle_text")}</span>
        <Textarea value={text} disabled={!canEdit} maxLength={200} rows={2} onChange={(event) => setTyped(event.target.value)} />
      </label>
      <p className="text-xs text-muted-foreground">{t("edit_subtitle_hint")}</p>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" disabled={!canEdit || !dirty || !trimmed} onClick={() => void saveTyped()}>
          {t("common:save")}
        </Button>
        {saved !== source ? (
          <Button size="sm" variant="outline" disabled={!canEdit} onClick={() => void save(null)}>
            {t("edit_subtitle_revert")}
          </Button>
        ) : null}
      </div>
    </div>
  );
}
