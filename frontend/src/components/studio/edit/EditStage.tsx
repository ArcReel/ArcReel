import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type FormEvent, type KeyboardEvent } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { AlertTriangle, Loader2, Pause, Play, Plus, SkipBack, SkipForward, Pencil, Scan } from "lucide-react";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { Dialog, DialogBody, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import type { EditTimelinePreviewMedia } from "@/types/edit-timeline";
import { previewAspect } from "@/utils/preview-aspect";
import { useStudio, useStudioProject } from "../studio-context";
import { audioPlacements } from "./audio-sync";
import { EditTimelineMenu } from "./EditTimelineMenu";
import { EditTracks } from "./EditTracks";
import { useEditSession, type EditView } from "./edit-session";
import { subtitleLayout } from "./subtitle-layout";
import { formatClock } from "./timeline-format";
import { fadeOpacity, usePreviewPlayer, type PreviewPlayer } from "./usePreviewPlayer";
import type { LaneState } from "./TimelineToolbar";

const InlinePromptOverlay = lazy(() => import("./InlinePromptOverlay"));
const NAME_MAX_LENGTH = 40;

/** 标题栏里的时间线切换、新建与更多操作；导出入口挂载位保持在其后。 */
export function TimelinePicker() {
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
        <SelectTrigger size="sm" aria-label={t("edit_view_timelines_aria")} data-testid="edit-timeline-picker" className="w-auto max-w-48">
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
    <Dialog open={open} onOpenChange={(next) => !next && !busy && onClose()}>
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
            <Button type="button" variant="outline" disabled={busy} onClick={onClose}>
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

/** 剪辑舞台正文：空态、加载与失败，或预览、草稿提示与四轨。 */
export function EditStageBody() {
  const { t } = useTranslation("dashboard");
  const session = useEditSession();
  const missing = session.status === "missing";
  if (missing || session.status === "error") {
    // 读失败时草稿仍在：照常显示，读到最新版之前不能重做
    return (
      <div className="flex flex-col gap-2 p-4">
        <div className="flex flex-wrap items-center gap-2">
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
        {session.draft ? <DraftBanner /> : null}
      </div>
    );
  }
  if (session.status === "loading" || !session.view) {
    if (session.status === "empty") return <EmptyTimelines />;
    return <p className="p-4 text-sm text-muted-foreground">{t("edit_view_loading")}</p>;
  }
  return <ReadyStage key={session.view.readout.timeline.id} view={session.view} />;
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

function ReadyStage({ view }: { view: EditView }) {
  const session = useEditSession();
  const project = useStudioProject();
  const aspect = previewAspect(project);
  const urlFor = useCallback(
    (clip: EditTimelinePreviewMedia["schedule"]["clips"][number]) =>
      API.getFileUrl(session.project, clip.video_path, clip.content_version_id ?? clip.video_version),
    [session.project],
  );
  const [off, setOff] = useState<LaneState>({});
  const [motion, setMotion] = useState(false);
  const audio = useMemo(() => audioPlacements(view.media).filter((item) => !off[item.kind]), [view.media, off]);
  const audioUrl = useCallback((placement: { sourceId: string }) => API.getFileUrl(session.project, placement.sourceId, null), [session.project]);
  const player = usePreviewPlayer(view.media, urlFor, audio, audioUrl, session.preview);
  const { setPlayhead, settled, prompt } = session;
  const [mountedPrompt, setMountedPrompt] = useState<string | null>(null);
  if (prompt && mountedPrompt !== prompt) setMountedPrompt(prompt);
  const activePrompt = prompt ?? mountedPrompt;
  const { pause } = player;
  useEffect(() => { if (prompt) pause(); }, [pause, prompt]);
  const { location, appLinkId } = useStudio();
  const { review, selection } = location;
  const clipId = selection?.kind === "clip" && selection.timeline_id === view.media.timeline_id ? selection.clip_id : null;
  const { clips, seek } = player;
  // 预解码静帧片段的图片，避免从视频片段切到分镜图片段时出现解码黑帧。
  useEffect(() => {
    for (const item of clips) {
      if (item.isImage && item.url) {
        const img = new Image();
        img.decoding = "sync";
        img.src = item.url;
      }
    }
  }, [clips]);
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
    if (clip && (time === null || time < clip.start || time >= clip.end)) seek(clip.start);
    else if (time !== null) seek(time);
  }, [appLinkId, clipId, clips, review, seek, settled]);
  const time = player.t;
  useEffect(() => setPlayhead(time), [setPlayhead, time]);
  useEffect(() => () => setPlayhead(0), [setPlayhead]);

  const onKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    const target = event.target as HTMLElement;
    if (prompt || event.key !== " " || target.closest("input,textarea,select,button,[role=combobox],[role=slider]")) return;
    event.preventDefault();
    player.toggle();
  };

  return (
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions -- 空格切换播放只是快捷键，播放按钮仍是主要入口
    <div className="flex min-h-0 flex-1 flex-col gap-(--studio-gap) surface-canvas" onKeyDown={onKeyDown}>
      <div className="surface-island flex min-h-40 flex-1 flex-col overflow-hidden">
        <Preview player={player} view={view} aspect={aspect} off={off} motion={motion} />
        <Transport player={player} motion={motion} toggleMotion={() => setMotion(!motion)} />
      </div>
      <DraftBanner />
      <EditTracks view={view} player={player} off={off} toggle={(id) => setOff({ ...off, [id]: !off[id] })} />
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

function Preview({ player, view, aspect, off, motion }: { off: LaneState; motion: boolean; player: PreviewPlayer; view: EditView; aspect: "9:16" | "16:9" }) {
  const { t } = useTranslation("dashboard");
  const session = useEditSession();
  // 先解构：attachStage 交给 ref，其余字段才是渲染用的状态。
  const { active, attachStage, buffering } = player;
  // 硬切前先把下一张分镜挂在视频下方，切换时沿用已解码的同一张图。
  const next = active?.key && !active.isImage ? player.clips[player.clips.indexOf(active) + 1] : null;
  const still = active?.isImage ? active : next?.isImage && !next.fadeIn ? next : null;
  const opacity = active?.isImage ? fadeOpacity(active, player.t) : 1;
  const zoom = active ? session.preview[active.clipId]?.zoom ?? 1 : 1;
  const push = motion && active?.isImage && active.end > active.start ? 1 + 0.08 * (player.t - active.start) / (active.end - active.start) : 1;
  const gap = active && !active.isImage && (!active.key || player.t >= active.pictureEnd) && player.t < active.holdStart;
  const subtitle = view.media.schedule.subtitles.find((item) => player.t >= item.start_us / 1e6 && player.t < (item.start_us + item.duration_us) / 1e6);
  const layout = subtitleLayout(aspect);
  const clip = active ? view.readout.clips.find((item) => item.id === active.clipId) : null;
  return (
    <div className="@container-size relative flex min-h-0 flex-1 items-center justify-center overflow-hidden bg-muted/60 dark:bg-black/20">
      <div
        role="region"
        aria-label={t("edit_view_player_aria")}
        data-testid="edit-preview"
        className={cn(
          "@container-size relative overflow-hidden rounded-lg surface-media",
          aspect === "9:16" ? "aspect-[9/16] w-[min(100cqw,calc(100cqh*9/16))]" : "aspect-video w-[min(100cqw,calc(100cqh*16/9))]",
        )}
      >
        <div className={cn("absolute inset-0 scale-(--zoom)", off.video && "opacity-0")} style={{ "--zoom": zoom } as CSSProperties}>
          {still?.url ? (
            <img
              src={still.url}
              alt=""
              decoding="sync"
              className="edit-still absolute inset-0 size-full object-contain opacity-(--o)"
              style={{ "--o": opacity, "--push": push } as CSSProperties}
            />
          ) : null}
          <div ref={attachStage} className="edit-video-stage absolute inset-0" />
          {gap ? (
            <div className="absolute inset-0 flex items-center justify-center text-sm">{t("edit_view_stage_gap")}</div>
          ) : null}
        </div>
        {subtitle && !off.subtitles ? (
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
        ) : null}
        {clip ? (
          <div className="pointer-events-none absolute inset-x-2 top-2 flex items-center justify-between gap-1 text-[11px]">
            <span className="min-w-0 truncate rounded-md glass-media px-1.5 py-0.5 tabular-nums">
              {clip.id} · {clip.unit_id}
            </span>
            {clip.status !== "ready" ? (
              <span className="inline-flex shrink-0 items-center gap-1 rounded-md glass-media px-1.5 py-0.5">
                <AlertTriangle aria-hidden className="size-3" />
                {t(`edit_clip_status_${clip.status}`)}
              </span>
            ) : null}
          </div>
        ) : null}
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
      </div>
    </div>
  );
}

function Transport({ player, motion, toggleMotion }: { player: PreviewPlayer; motion: boolean; toggleMotion: () => void }) {
  const session = useEditSession();
  const { active, clips } = player;
  const index = active ? clips.indexOf(active) : clips.length;
  const jump = (to: number) => {
    const clip = clips[to];
    if (!clip) return;
    player.seek(clip.start);
    session.select({ kind: "clip", id: clip.clipId });
  };
  const { t } = useTranslation("dashboard");
  return (
    <div className="@container flex shrink-0 flex-wrap items-center gap-1 border-t px-2 py-1.5">
      <Button size="icon-sm" variant="ghost" aria-label={t("edit_prev")} disabled={index <= 0} onClick={() => jump(index - 1)}><SkipBack /></Button>
      <Button size="icon-sm" onClick={player.toggle} disabled={!player.clips.length} aria-label={player.playing ? t("edit_view_pause") : t("edit_view_play")}>
        {player.playing ? <Pause aria-hidden /> : <Play aria-hidden />}
      </Button>
      <Button size="icon-sm" variant="ghost" aria-label={t("edit_next")} disabled={index + 1 >= clips.length} onClick={() => jump(index + 1)}><SkipForward /></Button>
      <span className="mx-1 font-mono text-xs text-subtle-foreground tabular-nums">
        <span data-testid="edit-playback-clock">{formatClock(player.t)}</span>{" "}
        <span className="text-muted-foreground">/ {formatClock(player.duration)}</span>
      </span>
      <div className="ml-auto flex shrink-0 gap-1">
        {active?.isImage && <Button className="edit-motion" variant="ghost" size="icon-sm" title={t("edit_motion")} aria-label={t("edit_motion")} aria-pressed={motion} onClick={toggleMotion}><Scan /></Button>}
        <Button size="sm" variant="secondary" title={t("edit_prompt")} aria-label={t("edit_prompt")}
          disabled={!active || session.exportRevision === null || session.view?.readout.clips.find((c) => c.id === active.clipId)?.status === "unit_deleted"}
          onClick={() => active && session.setPrompt(active.unitId)}><Pencil /><span className="hidden @min-[390px]:inline">{t("edit_prompt")}</span></Button>
      </div>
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
