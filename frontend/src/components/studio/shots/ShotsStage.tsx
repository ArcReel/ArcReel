import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Expand } from "lucide-react";
import { API } from "@/api";
import { CrossfadeImage } from "@/components/studio/shared/CrossfadeImage";
import { useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { Button } from "@/components/ui/button";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { useProjectsStore } from "@/stores/projects-store";
import { useStudio, useStudioProject } from "../studio-context";
import { buildStudioPath } from "../studio-location";
import { StudioFailureCanvas } from "../StudioPendingItems";
import { ShotsStageSkeleton } from "../shared/StudioSkeleton";
import { ScriptStatus } from "../StageHeader";
import { matchesShot, shotPreviewMode, useShotRead, videoResource, useShotsView, type EpisodeScriptRead } from "./episode-shots";
import { discardShotDraft, isDirty, isShotDraftPending, saveShotDraft, settleWrittenDraft, shotDraftKey, useShotDrafts, type ShotTarget } from "./shot-draft";
import { ShotGrid } from "./ShotGrid";
import { ShotFilmstripDock } from "./ShotFilmstripDock";
import { ShotClip } from "./ShotClip";
import { ShotVersionPopover } from "./ShotVersionPopover";
import { useVersions, VersionReadFailure } from "../shared/versions";
import { ShotStateOverlay } from "./ShotStateOverlay";

const ShotViewer = lazy(() => import("./ShotViewer").then((m) => ({ default: m.ShotViewer })));

function typing(target: EventTarget | null) {
  return target instanceof HTMLElement && (target.isContentEditable || !!target.closest("input, textarea, select, [role=combobox]"));
}

export function ShotsStage() {
  const read = useShotRead();
  const portrait = useStudioProject()?.aspect_ratio === "9:16";
  const [view, updateView] = useShotsView();
  useShotDraftGuard(read);
  const { location, go, appLinkId } = useStudio();
  const { review } = location;
  const videoRef = useRef<HTMLVideoElement>(null);
  const pendingStart = useRef<string | null>(null);
  const target = review?.target;
  const start = review?.time;
  const ready = read.status === "ready";
  const [instantGrid, setInstantGrid] = useState(false);
  const covered = view.grid || view.viewing;

  // 只在收到新的审片定位时让出舞台。开关会话和刷新脚本都不应打断后续操作。
  useLayoutEffect(() => {
    pendingStart.current = start ?? null;
    if (target) updateView({ grid: false, viewing: false, compareVersions: false });
  }, [appLinkId, target, start, updateView]);

  useLayoutEffect(() => {
    if (covered || !ready || pendingStart.current === null) return;
    // 一个请求只交给当时的片段一次，收起遮罩或稍后生成新版本时不重播。
    const time = Number(pendingStart.current);
    pendingStart.current = null;
    const element = videoRef.current;
    if (!element || document.hidden) return;
    // 元数据就绪前先设起播位置，放大时也能接手这个时间。遮挡只取消自动播放。
    element.currentTime = time;
    const play = () => {
      if (videoRef.current !== element || document.hidden) return;
      void element.play().catch(() => {});
    };
    if (element.readyState >= HTMLMediaElement.HAVE_METADATA) return play();
    element.addEventListener("loadedmetadata", play, { once: true });
    const cancel = () => element.removeEventListener("loadedmetadata", play);
    document.addEventListener("visibilitychange", cancel, { once: true });
    return () => {
      document.removeEventListener("visibilitychange", cancel);
      cancel();
    };
  }, [appLinkId, target, start, ready, covered]);


  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.isComposing || typing(event.target)
        || view.viewing || !read.shots.length) return;
      if (event.target instanceof Element && event.target.closest("[role=dialog],[role=alertdialog],[role=listbox],[role=menu],[aria-expanded=true],[aria-roledescription]")) return;
      if (document.querySelector('[data-slot="popover-content"], [role="alertdialog"], [role="menu"]')) return;
      const visible = read.shots.filter((shot) => matchesShot(shot, view));
      const index = visible.findIndex((shot) => location.selection?.kind === "shot" && shot.id === location.selection.shot_id);
      const shot = visible[index];
      if (event.key === "Escape" && view.grid) {
        event.preventDefault();
        updateView(view.selecting ? { selecting: false, picked: [] } : { grid: false });
      } else if ((event.code === "KeyG" || event.key.toLowerCase() === "g") && !event.repeat) {
        event.preventDefault();
        setInstantGrid(true);
        updateView(view.grid ? { grid: false, selecting: false, picked: [] } : { grid: true });
      } else if (!event.altKey && !view.selecting) {
        const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
        const next = visible[index + step];
        if (step && next) {
          event.preventDefault();
          go({ ...location, selection: { kind: "shot", shot_id: next.id } });
        } else if (
          event.key === " " && !event.repeat && (shot?.image || shot?.video) &&
          !(event.target instanceof Element && event.target.closest("button, a, video, audio, summary, [role=button], [role=tab], [role=slider], [role=menuitem]"))
        ) {
          event.preventDefault();
          updateView({ viewing: true, viewerMode: shot.video && (!shot.image || view.preview === "video") ? "video" : "image" });
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [read.shots, go, location, updateView, view]);

  const [viewerMounted, setViewerMounted] = useState(view.viewing);
  if (view.viewing && !viewerMounted) setViewerMounted(true);

  if (!ready || !read.shots.length) {
    const status = <ScriptStatus status={read.status} shots={read.shots} retry={read.retry} />;
    if (read.status === "loading") return <ShotsStageSkeleton status={status} />;
    return <>{status}<StudioFailureCanvas scriptOnly /></>;
  }
  return <div className="sg-content-enter relative flex min-h-0 flex-1 flex-col overflow-hidden" onPointerDownCapture={() => setInstantGrid(false)}>
    <div inert={view.grid} className="contents">
      <ShotPreview read={read} videoRef={videoRef} portrait={portrait} />
      <ShotFilmstripDock read={read} />
    </div>
    <ShotGrid read={read} open={view.grid} instant={instantGrid} />
    {viewerMounted && (
      <Suspense fallback={null}>
        <ShotViewer open={view.viewing} read={read} previewRef={videoRef} onClose={() => updateView({ viewing: false })} onClosed={() => updateView({ viewerMode: undefined, compareVersions: false })} />
      </Suspense>
    )}
  </div>;
}

/** 未保存的单镜草稿：换镜、切阶段或离开前统一询问保存或放弃；只改会话的地址变化不拦。 */
export function useShotDraftGuard(read: EpisodeScriptRead, inlineId?: string) {
  const { location } = useStudio();
  const id = inlineId ?? (location.selection?.kind === "shot" ? location.selection.shot_id : null);
  const { file, kind } = read;
  const episode = location.episode;
  const project = location.project;
  const target = useMemo<ShotTarget | null>(
    () => (id && file && episode !== null ? { project, episode, file, kind, id } : null),
    [project, episode, file, kind, id],
  );
  const draft = useShotDrafts((s) => (target ? s.drafts[shotDraftKey(target)] : undefined));
  const save = useCallback(() => (target ? saveShotDraft(target) : Promise.resolve(true)), [target]);
  const discard = useCallback(() => {
    if (target) discardShotDraft(target);
  }, [target]);
  const allowNavigation = useCallback(
    (to: string) => {
      const here = new URL(buildStudioPath(location), window.location.origin);
      const next = new URL(to, here);
      if (next.origin !== here.origin || next.pathname !== here.pathname) return false;
      if (inlineId) return next.searchParams.get("tl") === here.searchParams.get("tl") && next.searchParams.get("clip") === here.searchParams.get("clip");
      return next.searchParams.get("shot") === here.searchParams.get("shot");
    },
    [location, inlineId],
  );
  // 回执只确认写入。刷新失败时保留挂起的导航，手动重读或后台读到新修订后再检查有无后续输入。
  useLeaveGuard({ scope: inlineId ? "edit-prompt" : undefined, dirty: isDirty(draft), saving: isShotDraftPending(draft), save, discard, allowNavigation });
  // 写入后刷新失败的草稿：别处刷新读到写入后的修订时撤掉。
  const revision = read.revision;
  useEffect(() => {
    if (target) settleWrittenDraft(target, revision);
  }, [target, revision, draft?.written]);
}

function ShotPreview({ read, videoRef, portrait }: { portrait: boolean; read: EpisodeScriptRead; videoRef: React.RefObject<HTMLVideoElement | null> }) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const [view, updateView, selectPreview] = useShotsView();
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);
  const id = location.selection?.kind === "shot" ? location.selection.shot_id : null;
  const shot = id ? read.shots.find((item) => item.id === id) : undefined;
  const reference = read.kind === "video_units";
  const preview = reference ? "video" : shotPreviewMode(view.preview, shot);
  const video = preview === "video";
  const compare = preview === "compare";
  const mediaUrl = (path?: string | null) => path ? API.getFileUrl(location.project, path, fingerprint(path)) : null;
  const imageUrl = video ? null : mediaUrl(shot?.image);
  const clipUrl = video || compare ? mediaUrl(shot?.video) : null;

  const resource = video ? videoResource(read.kind) : "storyboards";
  const history = useVersions(location.project, resource, shot?.id ?? null);
  const unselected = video && !shot?.video ? history.list?.[0] : undefined;
  const draft = useShotDrafts((s) => id && location.episode ? s.drafts[shotDraftKey({ project: location.project, episode: location.episode, id })] : undefined);
  const disabled = !shot || !matchesShot(shot, view) || read.revision === null || isDirty(draft) || isShotDraftPending(draft);
  const openImage = () => updateView({ viewing: true, viewerMode: "image" });
  const openVideo = () => updateView({ viewing: true, viewerMode: "video" });
  const open = video ? openVideo : openImage;
  // 预览模式切换会重建画框。同一片段在视频与对照之间切换时接续播放位置。
  const resume = useRef<{ src: string; time: number; playing: boolean } | null>(null);
  useLayoutEffect(() => {
    const clip = videoRef.current;
    const saved = resume.current;
    resume.current = null;
    if (!clip || !saved || clip.src !== saved.src) return;
    clip.currentTime = saved.time;
    if (saved.playing && !document.hidden) void clip.play().catch(() => {});
  }, [preview, videoRef]);
  const panes = portrait ? "grid-cols-2" : "shot-landscape";
  return <>
    <div data-preview-shot={shot?.id} className="relative flex min-h-0 flex-1 items-center justify-center overflow-hidden bg-muted/65 p-3 dark:bg-[#0D0F13] [container-type:size]">
      {!shot ? <p className="text-sm text-muted-foreground">{t("studio_shot_pick")}</p> : imageUrl || clipUrl ? (
        <div className={`shot-preview grid size-full gap-[12px] ${compare ? panes : "grid-cols-1"}`}>
          {imageUrl && <StageFrame key="image" portrait={portrait} tag={compare ? t("shots_preview_image") : undefined}>
            <button type="button" className="relative size-full cursor-zoom-in" aria-label={t("shots_view", { id })} onClick={openImage}>
              <CrossfadeImage src={imageUrl} alt={shot.id} className="object-contain" fallback={null} />
            </button>
          </StageFrame>}
          {clipUrl && <StageFrame key="video" portrait={portrait} tag={compare ? t("shots_preview_video") : undefined}>
            <ShotClip src={clipUrl} videoRef={videoRef} covered={view.grid || view.viewing} onExpand={openVideo} />
          </StageFrame>}
        </div>
      ) : video && history.retry ? <VersionReadFailure retry={history.retry} />
        : video && !history.list ? <p role="status" className="text-sm text-muted-foreground">{t("common:loading")}</p>
        : unselected ? <div className="space-y-2 p-4 text-center text-sm">
            <p>{t("shots_video_unselected", { version: unselected.version })}</p>
            <Button size="sm" variant="secondary" onClick={open}>{t("shots_video_history")}</Button>
          </div>
        : <div className="max-w-md space-y-2 p-5 text-center text-sm"><p className="font-medium text-foreground">{t(video ? "shots_no_video" : "shots_no_image")}</p>
            <p className="line-clamp-4 text-xs text-muted-foreground wrap-anywhere">{shot.excerpt}</p></div>}
      {shot && <ShotStateOverlay shot={shot} video={video} comparingMedia={compare} disabled={disabled} />}
    </div>
    <div className="flex shrink-0 flex-wrap items-center gap-1 px-3 py-2">
      <div className="mr-auto flex min-w-0 flex-1 items-center gap-2 text-sm">
        <b className="rounded-lg bg-muted px-2 py-1 font-mono text-xs">{shot?.id}</b>
        <span className="truncate">{shot?.row.note || shot?.excerpt}</span>
      </div>
      {!reference && <SegmentedControl className="shot-seg" label={t("shots_preview_media")} value={preview}
        onChange={(mode) => {
          const clip = videoRef.current;
          if (clip && mode !== preview && mode !== "image") {
            resume.current = { src: clip.src, time: clip.currentTime, playing: !clip.paused };
          }
          selectPreview(mode);
        }} options={[
          { value: "image", label: t("shots_preview_image") },
          { value: "video", label: t("shots_preview_video") },
          { value: "compare", label: t("shots_preview_compare"), disabled: !shot?.image || !shot.video, title: t("shots_preview_compare_hint") },
        ]} />}
      <Button size="sm" variant="ghost" aria-keyshortcuts="Space" disabled={!imageUrl && !clipUrl && !unselected} onClick={open}>
        <Expand />{t("shots_view_short")}
      </Button>
      {shot && <ShotVersionPopover key={resource + shot.id} resource={resource} id={shot.id} history={history} disabled={disabled}
        compare={() => updateView({ viewing: true, viewerMode: video ? "video" : "image", compareVersions: true })} />}
    </div>
  </>;
}

function StageFrame({ portrait, tag, children }: { portrait: boolean; tag?: string; children: React.ReactNode }) {
  return (
    <div className="flex min-h-0 min-w-0 items-center justify-center [container-type:size]">
      <div className="surface-media relative overflow-hidden rounded-2xl shadow-[0_1px_2px_rgba(0,0,0,0.08),0_22px_50px_-22px_rgba(0,0,0,0.42)] ring-1 ring-black/8 dark:shadow-[0_0_0_1px_rgba(255,255,255,0.07),0_24px_56px_-20px_rgba(0,0,0,0.85)] dark:ring-white/8"
        style={{ aspectRatio: portrait ? "9/16" : "16/9", height: portrait ? "min(100cqh, 100cqw * 16 / 9)" : "min(100cqh, 100cqw * 9 / 16)" }}>
        {children}
        {tag && <span className="pointer-events-none absolute top-2 left-2">
          <span className="glass-media inline-block rounded-full px-2.5 py-1 text-xs font-medium">{tag}</span>
        </span>}
      </div>
    </div>
  );
}
