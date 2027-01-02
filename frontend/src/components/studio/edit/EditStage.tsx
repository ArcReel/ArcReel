import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type CSSProperties, type FormEvent, type KeyboardEvent } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { Loader2, Pause, Play, Plus, SkipBack, SkipForward } from "lucide-react";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { Dialog, DialogBody, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import type { EditTimelinePreviewMedia } from "@/types/edit-timeline";
import { previewAspect, type PreviewAspect } from "@/utils/preview-aspect";
import { useStudio, useStudioProject } from "../studio-context";
import { PreviewCanvas } from "../shared/PreviewCanvas";
import { EditStageSkeleton } from "../shared/StudioSkeleton";
import { StudioExport } from "../StudioExport";
import { audioPlacements } from "./audio-sync";
import { EditTimelineMenu } from "./EditTimelineMenu";
import { EditTracks } from "./EditTracks";
import { useEditSession, type EditView } from "./edit-session";
import { PLAYBACK_RATES, type PlaybackRate } from "./playback-rate";
import { subtitleLayout } from "./subtitle-layout";
import { formatClock } from "./timeline-format";
import { buildSubtitleIndex, findActiveSubtitle, findClipIndex } from "./timeline-search";
import { usePreviewPlayer, type PreviewPlayer } from "./usePreviewPlayer";

const InlinePromptOverlay = lazy(() => import("./InlinePromptOverlay"));
const NAME_MAX_LENGTH = 40;

/** 标题栏里的时间线切换、新建与更多操作；导出入口挂载位保持在其后。 */
function TimelinePicker() {
  const { t } = useTranslation("dashboard");
  const session = useEditSession();
  const [creating, setCreating] = useState(false);
  const { timelines, timeline } = session;
  if (!timelines?.length || !timeline) return null;
  return (
    <div className="flex min-w-0 items-center gap-1">
      <Select<string>
        value={timeline.id}
        onValueChange={(next) => next && session.switchTimeline(next)}
        items={timelines.map((item) => ({ value: item.id, label: item.name }))}
      >
        <SelectTrigger size="sm" aria-label={t("edit_view_timelines_aria")} data-testid="edit-timeline-picker" className="w-auto max-w-48 max-md:min-h-[40px] max-md:min-w-0">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {timelines.map((item) => (
            <SelectItem key={item.id} value={item.id}>
              {item.name}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      {session.readOnly ? null : (
        <>
          <Button variant="ghost" size="icon-sm" aria-label={t("edit_timeline_new")} title={t("edit_timeline_new")} onClick={() => setCreating(true)}>
            <Plus aria-hidden />
          </Button>
          <EditTimelineMenu
            projectName={session.project}
            timeline={timeline}
            onRenamed={session.reload}
            onDeleted={session.reload}
          />
          <NewTimelineDialog open={creating} onClose={() => setCreating(false)} />
        </>
      )}
    </div>
  );
}

function NewTimelineDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { t } = useTranslation("dashboard");
  const session = useEditSession();
  const fallback = t("edit_timeline_default_name", { count: (session.timelines?.length ?? 0) + 1 });
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const cancel = () => {
    setError(null);
    onClose();
  };
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    const failure = await session.createTimeline(name.trim() || fallback);
    setBusy(false);
    if (failure) setError(failure);
    else {
      setName("");
      onClose();
    }
  };
  return (
    <Dialog open={open} onOpenChange={(next) => !next && !busy && cancel()}>
      <DialogContent>
        <form onSubmit={(event) => void submit(event)}>
          <DialogHeader>
            <DialogTitle>{t("edit_timeline_new")}</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <Label htmlFor="edit-timeline-name">{t("edit_view_rename_label")}</Label>
            <Input
              id="edit-timeline-name"
              value={name}
              placeholder={fallback}
              maxLength={NAME_MAX_LENGTH}
              onChange={(event) => setName(event.target.value)}
            />
            <p className="text-xs text-muted-foreground">{t("edit_timeline_new_hint")}</p>
            {error ? <p role="alert" className="text-sm text-destructive">{error}</p> : null}
          </DialogBody>
          <DialogFooter>
            <Button type="button" variant="outline" disabled={busy} onClick={cancel}>
              {t("common:cancel")}
            </Button>
            <Button type="submit" disabled={busy}>
              {busy ? <Loader2 aria-hidden className="animate-spin" /> : null}
              {t("edit_timeline_create")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function EditHeader() {
  return <div className="flex h-10 shrink-0 items-center justify-between gap-2 border-b border-border/70 px-3 max-md:h-[48px] max-md:gap-1 max-md:px-2 max-md:[&_button]:min-h-[40px] max-md:[&_button:not([role=combobox])]:min-w-[40px]">
    <TimelinePicker />
    <StudioExport />
  </div>;
}

/** 剪辑舞台正文：空态、加载与失败，或预览、草稿提示与四轨。 */
export function EditStageBody() {
  const { t } = useTranslation("dashboard");
  const session = useEditSession();
  const project = useStudioProject();
  const aspect = project ? previewAspect(project) : "16:9";
  const header = session.timelines?.length || session.view ? <EditHeader /> : null;
  const missing = session.status === "missing";
  if (missing || session.status === "error") {
    // 读失败时草稿仍在：照常显示，读到最新版之前不能重做
    return (
      <>
        <div className="surface-island flex min-h-40 flex-1 flex-col overflow-hidden">
          {header}
          <div className="flex flex-wrap items-center gap-2 p-4">
            {missing ? (
              <p role="alert" className="text-sm text-warn">{t("edit_draft_missing", { name: session.view?.readout.timeline.name })}</p>
            ) : (
              <p role="alert" className="text-sm text-destructive">{session.error}</p>
            )}
            <Button variant="outline" size="sm" onClick={session.reload}>{t("edit_view_retry")}</Button>
            {missing && !session.draft ? (
              <Button variant="outline" size="sm" disabled={session.saving} onClick={session.discardDraft}>{t("common:discard_changes")}</Button>
            ) : null}
          </div>
        </div>
        {session.draft ? <DraftBanner /> : null}
      </>
    );
  }
  if (session.status === "empty") return (
    <div className="surface-island flex min-h-40 flex-1 flex-col overflow-hidden"><EmptyTimelines /></div>
  );
  if (session.status === "loading" || !session.view) return <EditStageSkeleton header={header} portrait={aspect === "9:16"} />;
  return <ReadyStage key={session.view.readout.timeline.id} view={session.view} aspect={aspect} />;
}

function EmptyTimelines() {
  const { t } = useTranslation("dashboard");
  const session = useEditSession();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const create = async () => {
    setBusy(true);
    setError(await session.createTimeline(t("edit_timeline_default_name", { count: 1 })));
    setBusy(false);
  };
  return (
    <div className="mx-auto flex max-w-md flex-col items-start gap-3 p-6">
      <p className="font-medium">{t("edit_view_empty_title")}</p>
      <p className="text-sm text-muted-foreground">{t("edit_view_empty_description")}</p>
      {session.readOnly ? null : (
        <Button disabled={busy} onClick={() => void create()}>
          {busy ? <Loader2 aria-hidden className="animate-spin" /> : <Plus aria-hidden />}
          {t("edit_timeline_from_script")}
        </Button>
      )}
      {error ? <p role="alert" className="text-sm text-destructive">{error}</p> : null}
    </div>
  );
}

function ReadyStage({ view, aspect }: { view: EditView; aspect: PreviewAspect }) {
  const session = useEditSession();
  const urlFor = useCallback(
    (clip: EditTimelinePreviewMedia["schedule"]["clips"][number]) =>
      API.getFileUrl(session.project, clip.video_path, clip.content_version_id ?? clip.video_version),
    [session.project],
  );
  const audio = useMemo(() => audioPlacements(view.media), [view.media]);
  const audioUrl = useCallback((placement: { sourceId: string }) => API.getFileUrl(session.project, placement.sourceId, null), [session.project]);
  const player = usePreviewPlayer(view.media, urlFor, audio, audioUrl);
  const { setPlayhead, settled, prompt } = session;
  const [mountedPrompt, setMountedPrompt] = useState<string | null>(null);
  if (prompt && mountedPrompt !== prompt) setMountedPrompt(prompt);
  const activePrompt = prompt ?? mountedPrompt;
  const { pause, clips, seek, getTime, subscribeTime } = player;
  useEffect(() => { if (prompt) pause(); }, [pause, prompt]);
  const { location, appLinkId } = useStudio();
  const { review, selection } = location;
  const clipId = selection?.kind === "clip" && selection.timeline_id === view.media.timeline_id ? selection.clip_id : null;
  const handled = useRef<string | null>(null);
  useEffect(() => {
    // 同一次审片等待读回，只定位一次。开关会话或后台更新排程都不应拉回播放头。
    const request = review ? JSON.stringify([review.target, review.time, appLinkId]) : null;
    if (request === handled.current) return;
    handled.current = null;
    if (!review || !settled) return;
    handled.current = request;
    const time = review.time === null ? null : Number(review.time);
    const clip = clipId ? clips.find((item) => item.clipId === clipId) : null;
    if (clip && (time === null || time < clip.start || time >= clip.end)) seek(clip.start, "clip");
    else if (time !== null) seek(time);
  }, [appLinkId, clipId, clips, review, seek, settled]);

  useEffect(() => {
    setPlayhead(getTime());
    return subscribeTime(setPlayhead);
  }, [getTime, setPlayhead, subscribeTime]);
  useEffect(() => () => setPlayhead(0), [setPlayhead]);

  const onKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    const target = event.target as HTMLElement;
    if (prompt || event.key !== " " || target.closest("input,textarea,select,button,[role=combobox],[role=slider]")) return;
    event.preventDefault();
    player.toggle();
  };

  return (
    // oxlint-disable-next-line jsx-a11y/no-static-element-interactions -- 空格切换播放只是快捷键，播放按钮仍是主要入口
    <div className="flex min-h-0 flex-1 flex-col gap-(--studio-gap) max-md:gap-1" onKeyDown={onKeyDown}>
      <div className="surface-island flex min-h-40 flex-1 flex-col overflow-hidden">
        <EditHeader />
        <Preview player={player} view={view} aspect={aspect} />
        <Transport player={player} />
      </div>
      <DraftBanner />
      <EditTracks view={view} player={player} />
      {activePrompt && (
        <Suspense fallback={null}>
          <InlinePromptOverlay
            id={activePrompt}
            open={!!prompt}
            onClosed={() => setMountedPrompt(null)}
          />
        </Suspense>
      )}
    </div>
  );
}

/** 闪白/黑场转场遮罩：直接操作 DOM，播放期间零 React 重渲染。 */
function FlashOverlay({ player }: { player: PreviewPlayer }) {
  const ref = useRef<HTMLDivElement>(null);
  const { getFlash, subscribeTime } = player;
  useLayoutEffect(() => {
    const node = ref.current;
    if (!node) return;
    const sync = () => {
      const flash = getFlash();
      if (!flash) {
        node.style.display = "none";
        return;
      }
      node.style.display = "";
      node.className = cn("pointer-events-none absolute inset-0", flash.white ? "bg-white" : "bg-black");
      node.style.opacity = String(flash.opacity);
    };
    sync();
    return subscribeTime(sync);
  }, [getFlash, subscribeTime]);
  return <div ref={ref} aria-hidden className="pointer-events-none absolute inset-0" style={{ display: "none" }} />;
}

/** 缺片尾段提示：仅在进出缺片区间时切换布尔状态。 */
function StageGapOverlay({ player }: { player: PreviewPlayer }) {
  const { t } = useTranslation("dashboard");
  const gap = useSyncExternalStore(
    player.subscribeTime,
    () => {
      const active = player.getActiveClip();
      const at = player.getTime();
      return !!(active && !active.isImage && (!active.key || at >= active.pictureEnd) && at < active.holdStart);
    },
  );
  if (!gap) return null;
  return <div className="absolute inset-0 flex items-center justify-center text-sm">{t("edit_view_stage_gap")}</div>;
}

/** 预览区字幕层：基于二分索引 O(log N) 查询，仅在活动字幕切换时重渲染。 */
function ActiveSubtitleOverlay({
  player,
  subtitles,
  aspect,
}: {
  player: PreviewPlayer;
  subtitles: EditTimelinePreviewMedia["schedule"]["subtitles"];
  aspect: PreviewAspect;
}) {
  const index = useMemo(() => buildSubtitleIndex(subtitles), [subtitles]);
  const subtitle = useSyncExternalStore(
    player.subscribeTime,
    () => findActiveSubtitle(index, player.getTime()),
  );
  if (!subtitle) return null;
  const layout = subtitleLayout(aspect);
  return (
    <p
      data-testid="edit-player-subtitle"
      className="pointer-events-none absolute top-(--subtitle-top) left-1/2 m-0 w-(--subtitle-width) -translate-x-1/2 -translate-y-1/2 text-center burned-subtitle"
      style={
        {
          "--subtitle-top": `${layout.centerFromTopPercent}%`,
          "--subtitle-width": `${layout.maxWidthPercent}%`,
          "--subtitle-size": `${layout.fontSizePercentOfShortSide}cqmin`,
        } as CSSProperties
      }
    >
      {subtitle.text}
    </p>
  );
}

function Preview({ player, view, aspect }: { player: PreviewPlayer; view: EditView; aspect: PreviewAspect }) {
  const { t } = useTranslation("dashboard");
  const session = useEditSession();
  const { attachStage, buffering } = player;
  const mobile = useStudio().layout?.mode === "mobile";
  const ready = useSyncExternalStore(player.subscribeTime, () => {
    if (!mobile) return true;
    const active = player.getActiveClip();
    return !active?.key || player.getFrameReady();
  });
  return (
    <div className="@container-size relative flex min-h-0 flex-1 items-center justify-center overflow-hidden bg-muted/60 dark:bg-black/20">
      <PreviewCanvas
        portrait={aspect === "9:16"}
        loading={!ready}
        role="region"
        aria-label={t("edit_view_player_aria")}
        data-testid="edit-preview"
      >
        <div className="absolute inset-0 isolate">
          <div ref={attachStage} className="absolute inset-0 isolate" />
          {ready && <FlashOverlay player={player} />}
          <StageGapOverlay player={player} />
        </div>
        {ready && <ActiveSubtitleOverlay player={player} subtitles={view.media.schedule.subtitles} aspect={aspect} />}
        {buffering ? (
          <span role="status" className="pointer-events-none absolute top-2.5 right-2.5 inline-flex items-center gap-1 rounded-md glass-media px-1.5 py-0.5 text-xs">
            <Loader2 aria-hidden className="size-3 animate-spin" />
            {t("edit_view_buffering")}
          </span>
        ) : null}
        {session.saving ? (
          <span role="status" className="pointer-events-none absolute right-2.5 bottom-2.5 rounded-md glass-media px-1.5 py-0.5 text-xs">
            {t("edit_saving")}
          </span>
        ) : null}
      </PreviewCanvas>
    </div>
  );
}

/** 播放时间码：仅在 0.1s 显示文本实际变化时直写 textContent，零 React 重渲染。 */
function PlaybackClock({ player }: { player: PreviewPlayer }) {
  const ref = useRef<HTMLSpanElement>(null);
  const { getTime, subscribeTime } = player;
  useLayoutEffect(() => {
    const node = ref.current;
    if (!node) return;
    let last = formatClock(getTime());
    node.textContent = last;
    return subscribeTime((at) => {
      const next = formatClock(at);
      if (next !== last) {
        last = next;
        node.textContent = next;
      }
    });
  }, [getTime, subscribeTime]);
  return <span ref={ref} data-testid="edit-playback-clock" />;
}

/** 上一段/下一段切换按钮：仅在跨越片段边界时重渲染。 */
function ClipSkipButton({
  player,
  direction,
}: {
  player: PreviewPlayer;
  direction: -1 | 1;
}) {
  const { t } = useTranslation("dashboard");
  const session = useEditSession();
  const { clips } = player;
  const index = useSyncExternalStore(
    player.subscribeTime,
    () => {
      const idx = findClipIndex(clips, player.getTime());
      return idx >= 0 ? idx : clips.length;
    },
  );
  const target = index + direction;
  const disabled = direction < 0 ? index <= 0 : target >= clips.length;
  const jump = () => {
    const clip = clips[target];
    if (!clip) return;
    player.seek(clip.start, "clip");
    session.select({ kind: "clip", id: clip.clipId });
  };
  return (
    <Button
      size="icon-sm"
      variant="ghost"
      aria-label={t(direction < 0 ? "edit_prev" : "edit_next")}
      disabled={disabled}
      onClick={jump}
    >
      {direction < 0 ? <SkipBack /> : <SkipForward />}
    </Button>
  );
}

const speedOptions = PLAYBACK_RATES.map(value => ({ value, label: `${value}x` }));

function Transport({ player }: { player: PreviewPlayer }) {
  const { t } = useTranslation("dashboard");
  return (
    <div className="@container flex shrink-0 flex-wrap items-center gap-1 border-t px-2 py-1.5 max-md:justify-center max-md:py-1 max-md:[&_button:not([role=combobox])]:size-[44px]">
      <ClipSkipButton player={player} direction={-1} />
      <Button size="icon-sm" onClick={player.toggle} disabled={!player.clips.length} aria-label={player.playing ? t("edit_view_pause") : t("edit_view_play")}>
        {player.playing ? <Pause aria-hidden /> : <Play aria-hidden />}
      </Button>
      <ClipSkipButton player={player} direction={1} />
      <span className="mx-1 font-mono text-xs text-subtle-foreground tabular-nums @max-[360px]:flex @max-[360px]:flex-col @max-[360px]:items-end">
        <PlaybackClock player={player} />{" "}
        <span className="text-muted-foreground">/ {formatClock(player.duration)}</span>
      </span>
      <Select<PlaybackRate> items={speedOptions} value={player.playbackRate}
        onValueChange={rate => { if (rate !== null) player.setPlaybackRate(rate); }}>
        <SelectTrigger size="sm" aria-label={t("edit_view_playback_speed")} title={t("edit_view_playback_speed")}
          className="w-[72px] gap-1 px-1.5 text-xs tabular-nums max-md:min-h-[44px]">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {speedOptions.map(({ value, label }) => (
            <SelectItem key={value} value={value} className="tabular-nums max-md:min-h-[44px]">{label}</SelectItem>
          ))}
        </SelectContent>
      </Select>
      {player.blocked ? <span role="status" className="text-xs text-warn">{t("edit_view_playback_blocked")}</span> : null}
    </div>
  );
}

function DraftBanner() {
  const { t } = useTranslation("dashboard");
  const session = useEditSession();
  const { draft, notice, timeline } = session;
  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(session.dismissNotice, 8000);
    return () => window.clearTimeout(timer);
  }, [notice, session.dismissNotice]);
  if (draft) {
    return (
      <div role="alert" data-testid="edit-draft" className="flex shrink-0 flex-wrap items-center gap-2 rounded-md border border-warn bg-warn/10 px-3 py-2 text-sm">
        <span className="min-w-0 flex-1">
          {draft.message} {t("edit_draft_kept", { summary: draft.summary })}
          {timeline && session.canRedo ? <span className="block text-xs text-muted-foreground">{t("edit_draft_latest", { revision: timeline.revision, summary: timeline.update_summary })}</span> : null}
        </span>
        <Button size="sm" disabled={session.saving || !session.canRedo} onClick={() => void session.redoDraft()}>{t("edit_draft_redo")}</Button>
        <Button size="sm" variant="outline" disabled={session.saving} onClick={session.discardDraft}>{t("common:discard_changes")}</Button>
      </div>
    );
  }
  if (notice) {
    return (
      <div role="status" className="flex shrink-0 items-center gap-2 rounded-md border border-border bg-muted px-3 py-2 text-sm">
        <span className="min-w-0 flex-1">{t("edit_rejected", { message: notice })}</span>
        <Button size="sm" variant="ghost" onClick={session.dismissNotice}>{t("common:close")}</Button>
      </div>
    );
  }
  return null;
}
