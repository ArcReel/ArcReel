import { aspectValue, previewAspect } from "@/utils/preview-aspect";
import { MediaScoreBadge } from "../shared/MediaScoreBadge";
import { DraftBadge } from "../shared/DraftBadge";
import { GroupHeading, VersionActions, VersionButtons } from "../shared/CandidateVersions";
import { useLayoutEffect, useRef, useState, type CSSProperties, type PointerEvent as ReactPointerEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { ChevronLeft, ChevronRight, GripVertical, Minus, Pause, Play, Plus, StepBack, StepForward, X } from "lucide-react";
import { cn } from "cn";
import { API, type VersionInfo } from "@/api";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useProjectsStore } from "@/stores/projects-store";
import { useStudio, useStudioProject } from "../studio-context";
import { matchesShot, shotPreviewMode, videoResource, useShotsView, type EpisodeScriptRead } from "./episode-shots";
import { isDirty, isShotDraftPending, shotDraftKey, useShotDrafts } from "./shot-draft";
import { useShotSwipe } from "./useShotSwipe";
import { ShotClip } from "./ShotClip";
import { ShotPresence } from "./ShotPresence";
import { useRestore } from "./ShotVersionPopover";
import { useVersions, versionUrl, VersionReadFailure } from "../shared/versions";

interface View { scale: number; x: number; y: number }
const FIT = { scale: 1, x: 0, y: 0 };
const clamp = (value: number) => Math.min(8, Math.max(0.5, value));

export function clampPan(view: View, width: number, height: number, imageWidth: number, imageHeight: number): View {
  const bound = (offset: number, pane: number, image: number) => {
    const scaled = image * view.scale;
    const limit = (pane + scaled) / 2 - Math.min(pane, scaled) * 0.3;
    return Math.max(-limit, Math.min(limit, offset));
  };
  return view.scale <= 1 ? { ...view, x: 0, y: 0 }
    : { ...view, x: bound(view.x, width, imageWidth), y: bound(view.y, height, imageHeight) };
}

export function zoomAtPoint(view: View, target: number, x: number, y: number): View {
  const scale = clamp(target);
  return { scale, x: x - (x - view.x) * scale / view.scale, y: y - (y - view.y) * scale / view.scale };
}

export function bounded(view: View, pane: HTMLElement | null) {
  const image = pane?.querySelector<HTMLImageElement>("[data-shot-viewer-image]");
  if (!pane || !image?.naturalWidth) return view;
  const scale = Math.min(pane.clientWidth / image.naturalWidth, pane.clientHeight / image.naturalHeight);
  return clampPan(view, pane.clientWidth, pane.clientHeight, image.naturalWidth * scale, image.naturalHeight * scale);
}

export function ShotViewer({ open = true, read, previewRef, onClose, onClosed }: {
  open?: boolean; read: EpisodeScriptRead; previewRef: React.RefObject<HTMLVideoElement | null>; onClose: () => void; onClosed?: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const [view, update, selectPreview] = useShotsView();
  const { project, episode } = location;
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);
  const id = location.selection?.kind === "shot" ? location.selection.shot_id : "";
  const index = read.shots.findIndex((shot) => shot.id === id);
  const shot = read.shots[index];
  const reference = read.kind === "video_units";
  const aspect = previewAspect(useStudioProject());
  const portrait = aspectValue(aspect) < 1;
  const video = reference || (view.viewerMode ?? shotPreviewMode(view.preview, shot)) === "video";
  const resource = video ? videoResource(read.kind) : "storyboards";
  const history = useVersions(project, resource, shot?.id ?? null, open);
  const list = history.list ?? [];
  const current = list.find((v) => v.is_current);
  const draft = useShotDrafts((s) => episode ? s.drafts[shotDraftKey({ project, episode, id })] : undefined);
  const { restore, blocked } = useRestore(resource, id,
    !shot || !matchesShot(shot, view) || read.revision === null || isDirty(draft) || isShotDraftPending(draft), list);
  const [zoom, setZoom] = useState<View>(FIT);
  const [wipe, setWipe] = useState(false);
  const key = JSON.stringify([project, episode, id, resource]);
  const { group, versions, a, b, pick } = useComparison(list, key, view.candidateGroup);
  const compare = view.compareVersions && versions.length >= 2;
  const path = video ? shot?.video : shot?.image;
  const unselected = video && !path && list.length > 0;
  const urlA = !compare && path ? API.getFileUrl(project, path, fingerprint(path)) : versionUrl(project, a);
  const urlB = versionUrl(project, b);
  const sliding = compare && !!urlB && wipe && !video;
  const player = useRef<HTMLVideoElement>(null);
  const strip = useRef<HTMLDivElement>(null);
  const stage = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    strip.current?.querySelector("[aria-current=true]")?.scrollIntoView({ inline: "center", block: "nearest" });
  }, [id, open]);
  const jump = (next: number) => {
    const target = read.shots[next];
    if (!target) return;
    setZoom(FIT);
    const nextVideo = reference || (video && !!target.video) || (!target.image && !!target.video);
    const viewerMode = nextVideo ? "video" : "image";
    update({ viewerMode, compareVersions: false, candidateGroup: undefined, preview: view.preview === "compare" ? "compare" : viewerMode });
    go({ ...location, review: undefined, selection: { kind: "shot", shot_id: target.id } });
  };
  const swipe = useShotSwipe(delta => jump(index + delta), zoom.scale <= 1);
  const changeZoom = (scale: number) => {
    const pane = stage.current?.querySelector<HTMLElement>(".shot-versions:not([inert]) [data-shot-viewer-image]")?.closest<HTMLElement>("[data-pan]");
    setZoom(bounded(zoomAtPoint(zoom, scale, 0, 0), pane ?? null));
  };
  const onKeyDown = (event: React.KeyboardEvent) => {
    if (event.defaultPrevented || !(event.target instanceof Element) || !event.currentTarget.contains(event.target)
      || event.target.closest("[role=combobox],[role=listbox],[role=slider],input,video")) return;
    if (event.key === "ArrowLeft") jump(index - 1);
    else if (event.key === "ArrowRight") jump(index + 1);
    else if (event.key === "+" || event.key === "=") changeZoom(zoom.scale * 1.25);
    else if (event.key === "-") changeZoom(zoom.scale / 1.25);
    else if (event.key === "0") setZoom(FIT);
    else return;
    event.preventDefault();
  };
  const modes = [
    ...(!reference ? [{ value: "image" as const, label: t("shots_preview_image") }] : []),
    { value: "video" as const, label: t("shots_preview_video") },
    ...(list.length > 1 ? [{ value: "compare" as const, label: t("shots_compare") }] : []),
  ];
  return (
    <Dialog open={open} onOpenChange={(next) => { if (!next) onClose(); }} onOpenChangeComplete={(next) => { if (!next) onClosed?.(); }}>
      <DialogContent size="viewer" aria-modal="true" showCloseButton={false} onKeyDown={onKeyDown}
        className="shot-darkroom surface-media w-screen max-w-none max-sm:w-screen rounded-none text-white backdrop-blur-md">
        <header className="grid grid-cols-[1fr_auto_1fr] items-center gap-3 p-3 max-md:grid-cols-[minmax(0,1fr)_auto] max-md:gap-1 max-md:pt-safe">
          <DialogTitle className="flex min-w-0 items-center gap-2">
            <span className="font-mono text-sm max-md:max-w-1/2 max-md:shrink-0 max-md:truncate">{id}</span><span className="truncate text-sm">{shot?.row.note || shot?.excerpt}</span>
            {current && <span className="glass-media rounded-lg px-2 py-1 font-mono text-xs">v{current.version}</span>}
            {video && current?.video_stage && (
              <DraftBadge
                stageRole={current.video_stage.role}
                draftStatus={current.video_stage.draft_status}
                draftResolution={current.video_stage.draft_resolution}
                expiresAt={current.video_stage.draft_expires_at}
                remainingSeconds={current.video_stage.draft_remaining_seconds}
                upgradedFromVersion={current.video_stage.upgraded_from_version}
                upgradedResolution={current.video_stage.upgraded_target_resolution}
                showExpiry
              />
            )}
          </DialogTitle>
          <SegmentedControl className="shot-seg max-md:col-span-2 max-md:justify-self-center" label={t("shots_preview_media")} options={modes} value={compare ? "compare" : video ? "video" : "image"}
            onChange={(mode) => {
              setZoom(FIT);
              if (mode === "compare") {
                update({ compareVersions: true });
              } else {
                if (view.preview !== "compare") selectPreview(mode);
                update({ viewerMode: mode, compareVersions: false, candidateGroup: undefined });
              }
            }} />
          <Button variant="ghost" className="justify-self-end max-md:col-start-2 max-md:row-start-1" aria-label={t("common:close")} onClick={onClose}><span className="max-md:hidden">Esc</span> <X /></Button>
        </header>
        <div ref={stage} {...swipe} data-viewer-shot={id} className="relative flex min-h-0 flex-1 touch-pan-y touch-pinch-zoom gap-1">
          <ShotPresence className="shot-versions absolute inset-0 flex gap-1">
            {!sliding && (!urlA ? <p className="m-auto">{t(!history.list && !history.retry ? "common:loading" : video ? "shots_no_video" : "shots_no_image")}</p>
              : <>
                <Pane tag={compare ? a && <PaneLabel slot="A" info={a} /> : undefined}>
                  {video ? <ShotClip src={urlA} videoRef={compare ? undefined : player} previewRef={compare ? undefined : previewRef} />
                    : <Zoomable src={urlA} view={zoom} onView={setZoom} />}
                </Pane>
                {compare && urlB && <Pane tag={b && <PaneLabel slot="B" info={b} />}>
                  {video ? <ShotClip src={urlB} /> : <Zoomable src={urlB} view={zoom} onView={setZoom} />}
                </Pane>}
              </>)}
          </ShotPresence>
          <ShotPresence className="shot-versions absolute inset-0 flex">
            {sliding && urlA && urlB && <Slider a={urlA} b={urlB} labelA={a && <PaneLabel slot="A" info={a} />} labelB={b && <PaneLabel slot="B" info={b} />} view={zoom} onView={setZoom} />}
          </ShotPresence>
          <Button size="icon" variant="ghost" className="glass-media absolute top-1/2 left-3 -translate-y-1/2" aria-label={t("studio_glass_dock_prev")}
            disabled={index <= 0} onClick={() => jump(index - 1)}><ChevronLeft /></Button>
          <Button size="icon" variant="ghost" className="glass-media absolute top-1/2 right-3 -translate-y-1/2" aria-label={t("studio_glass_dock_next")}
            disabled={index >= read.shots.length - 1} onClick={() => jump(index + 1)}><ChevronRight /></Button>
        </div>
        <footer className="flex flex-wrap items-center justify-between gap-2 p-3 text-xs max-md:max-h-[42dvh] max-md:overflow-y-auto max-md:overscroll-contain max-md:pb-safe">
          {!video && <div className="glass-media flex items-center gap-1 rounded-full px-1 max-md:max-w-full max-md:flex-wrap" role="group" aria-label={t("shots_viewer_zoom")}>
            <Button size="icon-sm" variant="ghost" aria-label={t("shots_viewer_zoom_out")} onClick={() => changeZoom(zoom.scale / 1.25)}><Minus /></Button>
            <span className="font-mono">{Math.round(zoom.scale * 100)}%</span>
            <Button size="icon-sm" variant="ghost" aria-label={t("shots_viewer_zoom_in")} onClick={() => changeZoom(zoom.scale * 1.25)}><Plus /></Button>
            <Button size="xs" variant="ghost" onClick={() => setZoom(FIT)}>{t("shots_viewer_fit")}</Button>
            <Button size="xs" variant="ghost" onClick={() => changeZoom(actualScale())}>{t("shots_viewer_actual")}</Button>
          </div>}
          {history.retry && <VersionReadFailure retry={history.retry} />}
          {video && !compare && urlA && <Transport key={urlA} player={player} />}
          {unselected && <span data-testid="shot-viewer-unselected">{t("shots_video_unselected", { version: a.version })}</span>}
          {(compare || unselected) && <div className="glass-media flex flex-wrap items-center gap-2 rounded-2xl p-1">
            <ComparisonControls {...{ project, resource, id, group, versions, a, pick, blocked, restore, wipe, video }}
              b={compare ? b : undefined} all={() => update({ candidateGroup: undefined })}
              changeWipe={next => { setWipe(next); setZoom(FIT); }} />
          </div>}
          {!compare && !unselected && current && <VersionActions compact project={project} resource={resource} id={id} info={current} />}
          {!compare && !video && <span className="text-white/60 max-md:hidden">{t("shots_viewer_hint")}</span>}
          <div ref={strip} className="glass-media flex max-w-full min-w-40 flex-1 gap-1 overflow-x-auto rounded-2xl p-2 sm:max-w-80">
            {read.shots.map((row, i) => <button type="button" key={row.id} aria-label={row.id} aria-current={id === row.id}
              className={cn("relative h-12 shrink-0 overflow-hidden rounded bg-white/10 aria-current:ring-2 aria-current:ring-primary", portrait && "min-w-10")} style={{ aspectRatio: aspect.replace(":", "/") }}
              onClick={() => jump(i)}>
              {row.thumbnail && <img alt="" loading="lazy" className="size-full object-cover" src={API.getFileUrl(project, row.thumbnail, fingerprint(row.thumbnail), { width: 160 })} />}
              <span className="absolute bottom-0 left-0 max-w-full truncate rounded-tr bg-black/65 px-1 font-mono text-[9px] tracking-tight">{row.id}</span>
            </button>)}
          </div>
        </footer>
      </DialogContent>
    </Dialog>
  );
}

function actualScale() {
  const image = document.querySelector<HTMLImageElement>(".shot-versions:not([inert]) [data-shot-viewer-image]");
  if (!image || !image.naturalWidth || !image.clientWidth || !image.clientHeight) return 1;
  // 适应窗口时图片按 object-contain 铺满容器，实际显示宽度取两边较紧的一边。
  const shown = Math.min(image.clientWidth, (image.clientHeight * image.naturalWidth) / image.naturalHeight);
  return clamp(image.naturalWidth / shown);
}

function VersionPick({ label, value, versions, onChange }: {
  label: string; value: number | null; versions: VersionInfo[]; onChange: (version: number) => void;
}) {
  const { t } = useTranslation("dashboard");
  const name = (info: VersionInfo) => `v${info.version}${info.is_current ? ` · ${t("shots_viewer_current")}` : ""}`;
  return (
    <label className="flex items-center gap-1.5">
      <span className="font-semibold">{label}</span>
      <Select<number> value={value} onValueChange={(next) => next !== null && onChange(next)}
        items={versions.map((info) => ({ value: info.version, label: name(info) }))}>
        <SelectTrigger size="sm" aria-label={t("shots_viewer_version", { slot: label })} className="w-auto"><SelectValue /></SelectTrigger>
        <SelectContent>
          {versions.map((info) => <SelectItem key={info.version} value={info.version}>{name(info)}</SelectItem>)}
        </SelectContent>
      </Select>
    </label>
  );
}

/** 缩放与平移只经 CSS 变量传给样式类，对比时两张图共用同一组值。 */
const PANNED = "translate-x-(--pan-x) translate-y-(--pan-y) scale-(--pan-scale)";

function PaneLabel({ slot, info }: { slot: string; info: VersionInfo }) {
  const { t } = useTranslation("dashboard");
  return <span className="inline-flex flex-wrap items-center gap-1">
    {slot} · v{info.version}{info.is_current && ` · ${t("shots_viewer_current")}`}
    {info.video_stage && (
      <DraftBadge
        stageRole={info.video_stage.role}
        draftStatus={info.video_stage.draft_status}
        draftResolution={info.video_stage.draft_resolution}
        expiresAt={info.video_stage.draft_expires_at}
        remainingSeconds={info.video_stage.draft_remaining_seconds}
        upgradedFromVersion={info.video_stage.upgraded_from_version}
        upgradedResolution={info.video_stage.upgraded_target_resolution}
        showExpiry
      />
    )}
    <MediaScoreBadge evaluation={info.evaluation} pending={info.evaluation_state === "pending"} />
  </span>;
}

function Pane({ tag, children }: { tag?: ReactNode; children: ReactNode }) {
  return (
    <div className="surface-media relative flex min-h-0 min-w-0 flex-1 items-center justify-center overflow-hidden rounded-lg">
      {children}
      {tag && <span className="glass-media absolute top-3 left-3 rounded-lg px-2.5 py-1 text-xs font-medium">{tag}</span>}
    </div>
  );
}

function seekTo(element: HTMLVideoElement, next: number) {
  element.pause();
  element.currentTime = next;
}

function Transport({ player }: { player: React.RefObject<HTMLVideoElement | null> }) {
  const { t } = useTranslation("dashboard");
  const [time, setTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [playing, setPlaying] = useState(false);
  useLayoutEffect(() => {
    const element = player.current;
    if (!element) return;
    const sync = () => {
      setTime(element.currentTime);
      setDuration(Number.isFinite(element.duration) ? element.duration : 0);
      setPlaying(!element.paused);
    };
    const events = ["loadedmetadata", "durationchange", "play", "pause", "timeupdate", "seeked"];
    events.forEach((event) => element.addEventListener(event, sync));
    sync();
    return () => events.forEach((event) => element.removeEventListener(event, sync));
  }, [player]);
  const seek = (next: number) => {
    const element = player.current;
    if (!element) return;
    seekTo(element, Math.max(0, Math.min(duration, next)));
    setTime(element.currentTime);
  };
  return <div className="glass-media flex items-center gap-1 rounded-full px-2 max-md:w-full">
    <Button size="icon-sm" variant="ghost" aria-label={t("shots_back_frame")} onClick={() => seek(time - 1 / 24)}><StepBack /></Button>
    <Button size="icon-sm" variant="ghost" aria-label={t(playing ? "shots_pause" : "shots_play")}
      onClick={() => playing ? player.current?.pause() : void player.current?.play().catch(() => {})}>{playing ? <Pause /> : <Play />}</Button>
    <Button size="icon-sm" variant="ghost" aria-label={t("shots_next_frame")} onClick={() => seek(time + 1 / 24)}><StepForward /></Button>
    <input className="max-md:min-w-0 max-md:flex-1" type="range" aria-label={t("shots_scrub")} value={time} step="any" min={0} max={duration} onChange={(event) => seek(Number(event.target.value))} />
    <span className="font-mono">{time.toFixed(1)} / {duration.toFixed(1)}s</span>
  </div>;
}

function usePan(view: View, onView: (view: View) => void) {
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const origin = useRef<{ x: number; y: number; distance: number; view: View } | null>(null);
  const position = () => {
    const [a, b] = pointers.current.values();
    if (!b) return { ...a, distance: 0 };
    return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, distance: Math.hypot(a.x - b.x, a.y - b.y) };
  };
  const end = (event: ReactPointerEvent) => {
    if (!pointers.current.delete(event.pointerId)) return;
    // 捏合后剩下的一指从当前位置继续平移。
    origin.current = pointers.current.size ? { ...position(), view } : null;
  };
  const zoom = (event: React.MouseEvent<HTMLElement>, scale: number) => {
    const rect = event.currentTarget.getBoundingClientRect();
    onView(bounded(zoomAtPoint(view, scale, event.clientX - rect.left - rect.width / 2,
      event.clientY - rect.top - rect.height / 2), event.currentTarget));
  };
  return {
    onWheel: (event: React.WheelEvent<HTMLElement>) => zoom(event, view.scale * Math.exp(-event.deltaY * 0.0016)),
    onDoubleClick: (event: React.MouseEvent<HTMLElement>) => view.scale > 1 ? onView(FIT) : zoom(event, 2.5),
    onPointerDown: (event: ReactPointerEvent) => {
      const active = pointers.current;
      if (event.button !== 0 || active.size >= 2 || (event.pointerType !== "touch" && (active.size || view.scale <= 1))) return;
      event.currentTarget.setPointerCapture(event.pointerId);
      active.set(event.pointerId, { x: event.clientX, y: event.clientY });
      origin.current = { ...position(), view };
    },
    onPointerMove: (event: ReactPointerEvent<HTMLElement>) => {
      const start = origin.current;
      if (!start || !pointers.current.has(event.pointerId)) return;
      pointers.current.set(event.pointerId, { x: event.clientX, y: event.clientY });
      if (!start.distance && start.view.scale <= 1) return;
      const point = position();
      let next = start.view;
      if (start.distance) {
        const rect = event.currentTarget.getBoundingClientRect();
        next = zoomAtPoint(start.view, start.view.scale * point.distance / start.distance,
          start.x - rect.left - rect.width / 2, start.y - rect.top - rect.height / 2);
      }
      onView(bounded({ ...next, x: next.x + point.x - start.x, y: next.y + point.y - start.y }, event.currentTarget));
    },
    onPointerUp: end, onPointerCancel: end, onLostPointerCapture: end,
  };
}
function ViewerImage({ src, previewSrc, primary }: { src: string; previewSrc?: string; primary?: boolean }) {
  const [phase, setPhase] = useState<"preview" | "revealing" | "full">(previewSrc ? "preview" : "full");
  useLayoutEffect(() => {
    if (phase !== "revealing") return;
    // A load before the first paint may skip the opacity transition and its end event.
    const fallback = window.setTimeout(() => setPhase("full"), 250);
    return () => window.clearTimeout(fallback);
  }, [phase]);
  const image = cn(PANNED, "size-full object-contain select-none");
  if (!previewSrc) return <img data-shot-viewer-image={primary} src={src} alt="" draggable={false} className={image} />;
  return (
    <>
      {phase !== "full" && (
        <img src={previewSrc} decoding="sync" alt="" aria-hidden draggable={false} className={cn(image, "absolute inset-0")} />
      )}
      <img
        data-shot-viewer-image={primary}
        src={src}
        alt=""
        draggable={false}
        className={cn(image, "relative transition-opacity duration-200 ease-(--sg-ease-out)", phase === "preview" && "opacity-0")}
        ref={(node) => {
          if (phase === "preview" && node?.complete && node.naturalWidth) setPhase("full");
        }}
        onLoad={() => setPhase((current) => current === "preview" ? "revealing" : current)}
        onTransitionEnd={() => setPhase("full")}
      />
    </>
  );
}

export function Zoomable({ src, previewSrc, view, onView }: { src: string; previewSrc?: string; view: View; onView: (view: View) => void }) {
  const pan = usePan(view, onView);
  const vars = { "--pan-x": `${view.x}px`, "--pan-y": `${view.y}px`, "--pan-scale": `${view.scale}` } as CSSProperties;
  return (
    <div data-pan {...pan} style={vars} className="relative flex size-full cursor-grab touch-none items-center justify-center active:cursor-grabbing max-md:overflow-clip">
      <ViewerImage key={previewSrc && src} src={src} previewSrc={previewSrc} primary />
    </div>
  );
}

export function Slider({ a, b, previewA, previewB, labelA, labelB, view, onView }: { a: string; b: string; previewA?: string; previewB?: string; labelA: ReactNode; labelB: ReactNode; view: View; onView: (view: View) => void }) {
  const { t } = useTranslation("dashboard");
  const [split, setSplit] = useState(50);
  const position = (pane: HTMLElement, value: number) => {
    // 在指针事件的同一帧同步裁切与分隔线，React 只更新读屏用的整数百分比。
    const next = Math.max(0, Math.min(100, value));
    pane.style.setProperty("--split", `${next}%`);
    setSplit(Math.round(next));
  };
  const [dragging, setDragging] = useState(false);
  const pan = usePan(view, onView);
  const layer = "absolute inset-0 flex items-center justify-center";
  // 两层铺满同一容器，裁切与分隔线都按容器宽度计算，图片缩放平移后仍对齐。
  const vars = {
    "--pan-x": `${view.x}px`,
    "--pan-y": `${view.y}px`,
    "--pan-scale": `${view.scale}`,
  } as CSSProperties;
  return (
    <div className="surface-media relative flex min-h-0 flex-1 flex-col overflow-hidden rounded-lg">
      <div data-pan {...pan} style={vars} className="relative min-h-0 flex-1 cursor-grab touch-none active:cursor-grabbing [--split:50%]">
        <div className={layer}><ViewerImage key={previewB && b} src={b} previewSrc={previewB} /></div>
        <div className={cn(layer, "[clip-path:inset(0_calc(100%-var(--split))_0_0)]")}>
          <ViewerImage key={previewA && a} src={a} previewSrc={previewA} primary />
        </div>
        <span className="glass-media absolute top-3 left-3 rounded-lg px-2.5 py-1 text-xs font-medium">{labelA}</span>
        <span className="glass-media absolute top-3 right-3 rounded-lg px-2.5 py-1 text-xs font-medium">{labelB}</span>
        <div className="pointer-events-none absolute inset-0 translate-x-(--split)">
          <div role="slider" data-dragging={dragging || undefined} aria-label={t("shots_viewer_split")} aria-valuemin={0} aria-valuemax={100} aria-valuenow={split}
            tabIndex={0} className="shot-wipe pointer-events-auto absolute inset-y-0 flex w-7 -translate-x-1/2 cursor-ew-resize touch-none items-center justify-center before:absolute before:inset-y-0 before:w-0.5 before:bg-white"
            onDoubleClick={(e) => e.stopPropagation()}
            onPointerDown={(e) => {
              e.stopPropagation();
              if (e.button !== 0 || !e.isPrimary) return;
              e.currentTarget.setPointerCapture(e.pointerId);
              setDragging(true);
            }}
            onLostPointerCapture={() => setDragging(false)}
            onPointerMove={(e) => {
              if (!e.currentTarget.hasPointerCapture(e.pointerId)) return;
              const pane = e.currentTarget.closest<HTMLElement>("[data-pan]")!;
              const rect = pane.getBoundingClientRect();
              position(pane, 100 * (e.clientX - rect.left) / rect.width);
            }}
            onKeyDown={(e) => {
              const delta = e.key === "ArrowLeft" || e.key === "ArrowDown" ? -1
                : e.key === "ArrowRight" || e.key === "ArrowUp" ? 1 : 0;
              const next = e.key === "Home" ? 0 : e.key === "End" ? 100 : delta ? split + delta : null;
              if (next === null) return;
              e.preventDefault();
              e.stopPropagation();
              position(e.currentTarget.closest<HTMLElement>("[data-pan]")!, next);
            }}>
            <GripVertical className="glass-media size-7 rounded-full p-1" />
          </div>
        </div>
      </div>
    </div>
  );
}

function useComparison(list: VersionInfo[], key: string, groupId?: string) {
  const [picks, setPicks] = useState<{ key: string; a?: number; b?: number }>({ key: "" });
  const group = groupId ? list.filter(v => v.candidate_group_id === groupId)
    .sort((a, b) => (a.candidate_index ?? 0) - (b.candidate_index ?? 0)) : [];
  const versions = group.length >= 2 ? group : list;
  const a = versions.find(v => key === picks.key && v.version === picks.a) ?? versions.find(v => v.is_current) ?? versions[0];
  const b = versions.find(v => key === picks.key && v.version === picks.b && v !== a)
    ?? versions.find(v => v !== a && a?.candidate_group_id && v.candidate_group_id === a.candidate_group_id)
    ?? versions.find(v => v !== a);
  const pick = (slot: "a" | "b", version: number) => setPicks({
    key, a: slot === "b" && version === a.version ? b?.version : a.version,
    b: slot === "a" && version === b?.version ? a.version : b?.version, [slot]: version,
  });
  return { group, versions, a, b, pick };
}

interface ComparisonTarget {
  project: string; resource: string; id: string;
  blocked: (info: VersionInfo) => boolean; restore: (info: VersionInfo) => Promise<void>;
}

function ComparisonControls({ project, resource, id, group, versions, a, b, pick, blocked, restore, wipe, video, all, changeWipe }:
  ComparisonTarget & Omit<ReturnType<typeof useComparison>, "b"> & {
    b?: VersionInfo; video: boolean; wipe: boolean; all: () => void; changeWipe: (next: boolean) => void;
  }) {
  const { t } = useTranslation("dashboard");
  return <>
    {group.length > 0 && <>
      <GroupHeading group={group} />
      <Button variant="ghost" size="xs" onClick={all}>{t("candidate_all")}</Button>
    </>}
    {b && !video && <SegmentedControl className="shot-seg" label={t("shots_viewer_compare")} value={wipe ? "wipe" : "side"}
      options={[{ value: "side", label: t("shots_viewer_compare_side") }, { value: "wipe", label: t("shots_viewer_compare_slide") }]}
      onChange={mode => changeWipe(mode === "wipe")} />}
    {[a, b].map((info, i) => info && <div className="flex flex-wrap items-center gap-1" key={i}>
      <VersionPick label={i ? "B" : "A"} value={info.version} versions={versions} onChange={v => pick(i ? "b" : "a", v)} />
      {!info.is_current && <Button size="sm" disabled={blocked(info) || info.restorable === false} onClick={() => void restore(info)}>
        {b && (i ? "B · " : "A · ")}{t("shots_restore")}
      </Button>}
      {b ? <VersionButtons compact project={project} resource={resource} id={id} info={info} />
        : <VersionActions compact project={project} resource={resource} id={id} info={info} />}
    </div>)}
  </>;
}

export function ImageComparison({ list, initialGroup, onClose, ...target }: ComparisonTarget & {
  list: VersionInfo[]; initialGroup: string; onClose: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const [groupId, setGroup] = useState<string | undefined>(initialGroup);
  const [view, onView] = useState(FIT);
  const [wipe, changeWipe] = useState(false);
  const selected = useComparison(list, target.id, groupId);
  const a = versionUrl(target.project, selected.a);
  const b = versionUrl(target.project, selected.b);
  const labelA = <PaneLabel slot="A" info={selected.a} />;
  const labelB = selected.b && <PaneLabel slot="B" info={selected.b} />;
  return <Dialog open onOpenChange={open => { if (!open) onClose(); }}>
    <DialogContent size="viewer" showCloseButton={false} className="shot-darkroom surface-media w-screen max-w-none max-sm:w-screen rounded-none text-white backdrop-blur-md">
      <header className="flex items-center justify-between gap-2 p-3 max-md:pt-safe">
        <DialogTitle className="truncate">{target.id} · {t("shots_compare")}</DialogTitle>
        <Button variant="ghost" aria-label={t("common:close")} onClick={onClose}><X /></Button>
      </header>
      <div className="shot-versions relative flex min-h-0 flex-1 gap-1">
        {a && b && (wipe ? <Slider {...{ a, b, labelA, labelB, view, onView }} /> : <>
          <Pane tag={labelA}><Zoomable src={a} view={view} onView={onView} /></Pane>
          <Pane tag={labelB}><Zoomable src={b} view={view} onView={onView} /></Pane>
        </>)}
      </div>
      <footer className="glass-media flex flex-wrap items-center justify-center gap-2 p-3 text-xs max-md:max-h-[42dvh] max-md:overflow-y-auto max-md:overscroll-contain max-md:pb-safe">
        <ComparisonControls {...target} {...selected} video={false} wipe={wipe} changeWipe={changeWipe} all={() => setGroup(undefined)} />
      </footer>
    </DialogContent>
  </Dialog>;
}
