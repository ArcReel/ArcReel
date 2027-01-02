import { aspectValue, previewAspect } from "@/utils/preview-aspect";
import { ShotViewfinder } from "./ShotViewfinder";
import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Expand, FileText, Grid2X2 } from "lucide-react";
import { API, type FileUrlOptions } from "@/api";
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
import { hasShotTaskOverlay, matchesShot, shotPreviewMode, useShotRead, videoResource, useShotsView, type EpisodeScriptRead } from "./episode-shots";
import { discardShotDraft, isDirty, isShotDraftPending, saveShotDraft, settleWrittenDraft, shotDraftKey, useShotDrafts, type ShotTarget } from "./shot-draft";
import { PreviewCanvas, PreviewGrid, StageFrame } from "./ShotPreviewLayout";
import { MediaScoreBadge } from "../shared/MediaScoreBadge";
import { DraftBadge } from "../shared/DraftBadge";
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
  const visible = useMemo(() => read.shots.filter(shot => matchesShot(shot, view)), [read.shots, view]);
  const selectedId = location.selection?.kind === "shot" ? location.selection.shot_id : null;
  const selectedExists = selectedId !== null && read.shots.some(shot => shot.id === selectedId);
  const index = visible.findIndex(shot => shot.id === selectedId);
  const first = visible[0]?.id ?? read.shots[0]?.id;
  useLayoutEffect(() => {
    if (ready && first && !selectedExists) {
      go({ ...location, selection: { kind: "shot", shot_id: first } }, { replace: true });
    }
  }, [ready, first, selectedExists, go, location]);

  // 只在收到新的审片定位时让出舞台。开关会话和刷新脚本都不应打断后续操作。
  useLayoutEffect(() => {
    pendingStart.current = start ?? null;
    if (target) updateView({ grid: false, viewing: false, compareVersions: false, candidateGroup: undefined });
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
  }, [visible, index, read.shots.length, go, location, updateView, view]);

  const [viewerMounted, setViewerMounted] = useState(view.viewing);
  if (view.viewing && !viewerMounted) setViewerMounted(true);

  const { t } = useTranslation("dashboard");
  if (!ready || !read.shots.length) {
    const status = <ScriptStatus status={read.status} shots={read.shots} retry={read.retry} />;
    if (read.status === "loading") return <ShotsStageSkeleton status={status} />;
    if (read.status === "missing") {
      return (
        <div className="flex min-h-0 flex-1 items-center justify-center p-8">
          <div className="surface-raised flex w-full max-w-sm flex-col items-center gap-4 rounded-2xl p-7 text-center ring-1 ring-border/60">
            <span
              aria-hidden
              className="grid size-12 place-items-center rounded-2xl bg-primary/10 text-primary ring-1 ring-primary/15"
            >
              <FileText className="size-5" />
            </span>
            <div className="space-y-1.5">
              {location.episode !== null && (
                <p className="text-xs font-medium text-muted-foreground">
                  {t("studio_episode_number", { episode: location.episode })}
                </p>
              )}
              <h3 className="text-base font-semibold tracking-tight text-foreground">
                {t("studio_script_missing")}
              </h3>
              <p className="text-xs leading-relaxed text-muted-foreground text-pretty">
                {t("shots_missing_script_hint")}
              </p>
            </div>
            <Button
              size="sm"
              className="rounded-full px-4"
              onClick={() => go({ ...location, stage: "script", selection: null })}
            >
              {t("pending_patch_episode_script")}
            </Button>
          </div>
        </div>
      );
    }
    return <div className="flex min-h-0 flex-col gap-3 p-5">
      {read.status === "error" ? status : <StudioFailureCanvas scriptOnly fallback={status} />}
    </div>;
  }
  return <div className="relative flex min-h-0 flex-1 flex-col overflow-hidden" onPointerDownCapture={() => setInstantGrid(false)}>
    <div inert={view.grid} className="contents">
      <ShotPreview read={read} videoRef={videoRef} onStep={delta => {
        const next = visible[index + delta];
        if (next) go({ ...location, selection: { kind: "shot", shot_id: next.id } });
      }} />
      <ShotFilmstripDock read={read} />
    </div>
    <ShotGrid read={read} open={view.grid} instant={instantGrid} />
    {viewerMounted && (
      <Suspense fallback={null}>
        <ShotViewer open={view.viewing} read={read} previewRef={videoRef} onClose={() => updateView({ viewing: false })} onClosed={() => updateView({ viewerMode: undefined, compareVersions: false, candidateGroup: undefined })} />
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
  useLeaveGuard({ scope: inlineId ? "edit-prompt" : undefined, dirty: isDirty(draft), saving: isShotDraftPending(draft), save, discard, allowNavigation });
  const revision = read.revision;
  useEffect(() => {
    if (target) settleWrittenDraft(target, revision);
  }, [target, revision, draft?.sync.status]);
}

function ShotPreview({ read, videoRef, onStep }: { onStep: (delta: number) => void; read: EpisodeScriptRead; videoRef: React.RefObject<HTMLVideoElement | null> }) {
  const { t } = useTranslation("dashboard");
  const { location, layout } = useStudio();
  const [view, updateView, selectPreview] = useShotsView();
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);
  const id = location.selection?.kind === "shot" ? location.selection.shot_id : null;
  const shot = id ? read.shots.find((item) => item.id === id) : undefined;
  const note = shot?.row.note || (read.kind === "segments" && shot?.excerpt.slice(0, 80));
  const reference = read.kind === "video_units";
  const project = useStudioProject();
  const imageAspect = previewAspect(project);
  const videoAspect = previewAspect(project, "video");
  const preview = reference ? "video" : shotPreviewMode(view.preview, shot);
  const video = preview === "video";
  const compare = preview === "compare";
  const aspect = video ? videoAspect : imageAspect;
  const overlay = hasShotTaskOverlay(shot);
  const mediaUrl = (path?: string | null, options?: FileUrlOptions) =>
    path ? API.getFileUrl(location.project, path, fingerprint(path), options) : null;
  const imageUrl = video ? null : mediaUrl(shot?.image, { width: 1280 });
  const imagePreviewUrl = video ? null : mediaUrl(shot?.image, { width: 320 });
  const clipUrl = video || compare ? mediaUrl(shot?.video) : null;
  const videoThumbPath = (shot?.row.generated_assets as { video_thumbnail?: string | null } | undefined)?.video_thumbnail ?? null;
  const videoPosterUrl = video ? mediaUrl(videoThumbPath, { width: 160 }) : null;

  const resource = video ? videoResource(read.kind) : "storyboards";
  const boardScore = shot?.flags?.find(item => item.resource_type === "storyboards");
  const videoScore = shot?.flags?.find(item => item.resource_type === videoResource(read.kind));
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
  return <>
    <PreviewCanvas shotId={shot?.id} onStep={onStep} trackSwipe={layout.mode === "mobile"}>
      {!shot ? (
        <Button variant="secondary" onClick={() => updateView({ grid: true })}>
          <Grid2X2 />{t("shots_grid_title", { count: read.shots.length })}
        </Button>
      ) : imageUrl || clipUrl ? (
        <PreviewGrid compare={compare} portrait={aspectValue(aspect) < 1}>
          {imageUrl && <StageFrame key="image" aspect={imageAspect} tag={compare ? t("shots_preview_image") : undefined}>
            <button type="button" data-preview-media className="relative size-full cursor-zoom-in" aria-label={t("shots_view", { id })} onClick={openImage}>
              <CrossfadeImage src={imageUrl} previewSrc={imagePreviewUrl} alt={shot.id} className="object-contain" fallback={null} />
            </button>
          </StageFrame>}
          {clipUrl && <StageFrame key="video" aspect={videoAspect} tag={compare ? t("shots_preview_video") : undefined}>
            <ShotClip src={clipUrl} videoRef={videoRef} covered={view.grid || view.viewing} onExpand={openVideo} />
          </StageFrame>}
        </PreviewGrid>
      ) : video && history.retry ? <VersionReadFailure retry={history.retry} />
        : video && !history.list ? <p role="status" className="text-sm text-muted-foreground">{t("common:loading")}</p>
        : unselected ? <div className="space-y-2 p-4 text-center text-sm">
            <p>{t("shots_video_unselected", { version: unselected.version })}</p>
            <Button size="sm" variant="secondary" onClick={open}>{t("shots_video_history")}</Button>
          </div>
        : !overlay && read.file && <PreviewGrid portrait={aspectValue(aspect) < 1}>
            <StageFrame aspect={aspect}>
              <ShotViewfinder key={shot.id} shot={shot} file={read.file} video={video} disabled={disabled} />
            </StageFrame>
          </PreviewGrid>}
      {shot && <ShotStateOverlay shot={shot} video={video} comparingMedia={compare} disabled={disabled} />}
    </PreviewCanvas>
    <div className="flex shrink-0 flex-wrap items-center gap-1 px-3 py-2 max-md:justify-between max-md:gap-x-0.5">
      <div className={`mr-auto flex min-w-0 flex-1 flex-wrap items-center gap-2 text-sm max-md:min-w-12 ${note ? "max-md:basis-full" : ""}`}>
        <b className="rounded-lg bg-muted px-2 py-1 font-mono text-xs max-md:max-w-full max-md:shrink-0 max-md:truncate max-md:px-1">{shot?.id}</b>
        {!video && <MediaScoreBadge evaluation={boardScore} prefix={compare ? t("shots_preview_image") : undefined} />}
        {(video || compare) && <MediaScoreBadge evaluation={videoScore} prefix={compare ? t("shots_preview_video") : undefined} />}
        {(video || compare) && shot?.status && (
          <DraftBadge
            stageRole={shot.status.current_video_role}
            draftStatus={shot.status.current_video_draft_status}
            draftResolution={shot.status.current_video_draft_resolution}
            expiresAt={shot.status.current_video_draft_expires_at}
            upgradedFromVersion={shot.status.current_video_upgraded_from_version}
            showExpiry
          />
        )}
        {note && <span className="min-w-0 flex-1 truncate">{note}</span>}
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
      <Button size="sm" variant="ghost" aria-label={t("shots_view_short")} aria-keyshortcuts="Space" disabled={!imageUrl && !clipUrl && !unselected} onClick={open}>
        <Expand className="max-md:size-5" /><span className="max-md:hidden">{t("shots_view_short")}</span>
      </Button>
      {shot && <ShotVersionPopover key={resource + shot.id} resource={resource} id={shot.id} history={history} disabled={disabled} currentPoster={videoPosterUrl}
        compare={candidateGroup => updateView({ candidateGroup, viewing: true, viewerMode: video ? "video" : "image", compareVersions: true })} />}
    </div>
  </>;
}
