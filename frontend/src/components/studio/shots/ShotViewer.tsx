import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type PointerEvent as ReactPointerEvent, type ReactNode, type WheelEvent } from "react";
import { useTranslation } from "react-i18next";
import { ChevronLeft, ChevronRight, Maximize, Minus, Plus, Scan } from "lucide-react";
import { cn } from "cn";
import { API, type VersionInfo } from "@/api";
import { refreshAfterWrite } from "@/components/canvas/shared/refreshAfterWrite";
import { VersionTimeMachine } from "@/components/canvas/timeline/VersionTimeMachine";
import { Button } from "@/components/ui/button";
import { ButtonGroup } from "@/components/ui/button-group";
import { Dialog, DialogBody, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { isResourceBusy, useActiveResourceIds } from "@/stores/tasks-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useStudio } from "../studio-context";
import { matchesShot, videoResource, useShotsView, type EpisodeScriptRead } from "./episode-shots";

type Compare = "off" | "side" | "slide";
interface View {
  scale: number;
  x: number;
  y: number;
}
const FIT: View = { scale: 1, x: 0, y: 0 };
const clamp = (value: number) => Math.min(8, Math.max(0.25, value));

/**
 * 统一查看浮层：缩放、平移、键盘左右翻看全集，并排或滑动对比两个版本。翻镜即切换当前选中镜头。
 */
export function ShotViewer({ read, previewRef, onClose }: {
  read: EpisodeScriptRead;
  previewRef: React.RefObject<HTMLVideoElement | null>;
  onClose: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const [view, , selectPreview] = useShotsView();
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);
  const id = location.selection?.kind === "shot" ? location.selection.shot_id : null;
  const index = read.shots.findIndex((shot) => shot.id === id);
  const shot = index >= 0 ? read.shots[index] : undefined;
  // 视频与新分镜并行生成后，片段可能只留在版本列表里、没有选为当前；仍要能找到、预览并经版本入口恢复。
  const reference = read.kind === "video_units";
  const resource = videoResource(read.kind);
  const task = reference ? "reference_video" : "video";
  const active = useActiveResourceIds(task, location.project);
  const videoHistory = useVersions(location.project, resource, shot && !shot.video ? shot.id : null);
  const hasVideo = !!shot?.video || !!videoHistory.list?.length;
  const media = reference || (hasVideo && (!shot?.image || view.preview === "video")) ? "video" : "image";
  const unselected = media === "video" && !shot?.video;
  const [zoom, setZoom] = useState<View>(FIT);
  const [chosen, setCompare] = useState<Compare>("off");
  const mediaVersions = useVersions(location.project, media === "image" ? "storyboards" : resource, shot && !unselected ? shot.id : null);
  const versions = unselected ? videoHistory : mediaVersions;
  const retry = versions.retry ?? videoHistory.retry;
  const [picks, setPicks] = useState<{ key: string; a: number | null; b: number | null }>({ key: "", a: null, b: null });
  const waitingForVideo = !!shot && !shot.video && !videoHistory.list;
  const versionKey = `${location.project}:${shot?.id}:${media}`;
  const ordered = versions.list ?? [];
  // 视频只提供单个与并排；从图片的「滑动」切到视频时按并排处理，切回图片恢复滑动。不足两版时只看单个。
  const modes: Compare[] = media === "video" ? ["off", "side"] : ["off", "side", "slide"];
  const canCompare = ordered.length > 1;
  const compare: Compare = !canCompare ? "off" : modes.includes(chosen) ? chosen : "side";
  const current = ordered.find((v) => v.is_current) ?? ordered[0];
  const a = picks.key === versionKey && ordered.some((v) => v.version === picks.a) ? picks.a : (current?.version ?? null);
  const b = picks.key === versionKey && ordered.some((v) => v.version === picks.b) ? picks.b : (ordered.find((v) => v.version !== a)?.version ?? null);
  const setPick = (slot: "a" | "b", version: number) => setPicks({ key: versionKey, a, b, [slot]: version });

  const flip = (step: number) => {
    const next = read.shots[index + step];
    if (!next) return;
    setZoom(FIT);
    go({ ...location, selection: { kind: "shot", shot_id: next.id } });
  };

  const onKeyDown = (event: React.KeyboardEvent) => {
    // 历史版本面板挂在 portal 中，方向键只在查看器本身翻镜。
    if (!(event.target instanceof Element) || !event.currentTarget.contains(event.target)) return;
    if (event.target.closest("[role=combobox], [role=listbox], [aria-expanded=true], input, video")) return;
    if (event.key === "ArrowLeft") flip(-1);
    else if (event.key === "ArrowRight") flip(1);
    else if (event.key === "+" || event.key === "=") setZoom((z) => ({ ...z, scale: clamp(z.scale * 1.25) }));
    else if (event.key === "-") setZoom((z) => ({ ...z, scale: clamp(z.scale / 1.25) }));
    else if (event.key === "0") setZoom(FIT);
    else return;
    event.preventDefault();
  };

  const fileUrl = (info: VersionInfo | undefined) =>
    info?.file_url ?? (info?.file ? API.getFileUrl(location.project, info.file, info.version) : null);
  const livePath = media === "image" ? shot?.image : shot?.video;
  const liveUrl = livePath ? API.getFileUrl(location.project, livePath, fingerprint(livePath)) : null;
  const urlA = compare === "off" ? (liveUrl ?? (unselected ? fileUrl(ordered[0]) : null)) : fileUrl(ordered.find((v) => v.version === a));
  const urlB = fileUrl(ordered.find((v) => v.version === b));

  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose(); }}>
      <DialogContent size="viewer" className="max-w-[calc(100%-2rem)]" onKeyDown={onKeyDown}>
        <DialogHeader>
          <div className="flex flex-wrap items-center gap-2">
          <DialogTitle className="flex min-w-0 items-baseline">
            <span className="shrink-0 font-mono">{shot?.id ?? id}</span>
            {shot?.excerpt && <span className="ml-2 min-w-0 truncate text-sm font-normal text-muted-foreground">{shot.excerpt}</span>}
          </DialogTitle>
          <div className="ml-auto flex flex-wrap items-center gap-2">
            {!reference && <ButtonGroup aria-label={t("shots_preview_media")}>
              {(["image", "video"] as const).map((kind) => (
                <Button key={kind} size="sm" variant={media === kind ? "secondary" : "ghost"} aria-pressed={media === kind}
                  disabled={kind === "image" ? !shot?.image : !hasVideo}
                  onClick={() => { setZoom(FIT); selectPreview(kind); }}>
                  {t(kind === "image" ? "shots_preview_image" : "shots_preview_video")}
                </Button>
              ))}
            </ButtonGroup>}
            {media === "image" && (
              <ButtonGroup aria-label={t("shots_viewer_zoom")}>
                <Button size="icon-sm" variant="ghost" aria-label={t("shots_viewer_zoom_out")} title={t("shots_viewer_zoom_out")}
                  onClick={() => setZoom((z) => ({ ...z, scale: clamp(z.scale / 1.25) }))}><Minus aria-hidden /></Button>
                <span className="min-w-12 self-center text-center text-xs tabular-nums">{Math.round(zoom.scale * 100)}%</span>
                <Button size="icon-sm" variant="ghost" aria-label={t("shots_viewer_zoom_in")} title={t("shots_viewer_zoom_in")}
                  onClick={() => setZoom((z) => ({ ...z, scale: clamp(z.scale * 1.25) }))}><Plus aria-hidden /></Button>
                <Button size="icon-sm" variant="ghost" aria-label={t("shots_viewer_fit")} title={t("shots_viewer_fit")}
                  onClick={() => setZoom(FIT)}><Scan aria-hidden /></Button>
                <Button size="icon-sm" variant="ghost" aria-label={t("shots_viewer_actual")} title={t("shots_viewer_actual")}
                  onClick={() => setZoom({ ...FIT, scale: actualScale() })}><Maximize aria-hidden /></Button>
              </ButtonGroup>
            )}
            <ButtonGroup aria-label={t("shots_viewer_compare")}>
              {modes.map((mode) => (
                <Button key={mode} size="sm" variant={compare === mode ? "secondary" : "ghost"} aria-pressed={compare === mode}
                  disabled={mode !== "off" && !canCompare} onClick={() => setCompare(mode)}>
                  {t(media === "video" && mode === "off" ? "shots_viewer_single_video" : `shots_viewer_compare_${mode}`)}
                </Button>
              ))}
            </ButtonGroup>
          </div>
          </div>
        </DialogHeader>
        <DialogBody data-viewer-shot={shot?.id} className="flex flex-col overflow-hidden">
          <div className="flex min-h-0 flex-1 flex-col gap-2">
          {retry && <VersionReadFailure retry={retry} />}
          {(unselected || reference) && shot && ordered[0] && (
            <div data-testid={unselected ? "shot-viewer-unselected" : undefined} className="flex flex-wrap items-center gap-2 text-xs">
              {unselected && <span>{t("shots_video_unselected", { version: ordered[0].version })}</span>}
              <VersionTimeMachine projectName={location.project} key={shot.id} resourceType={resource} resourceId={shot.id}
                readOnly={!matchesShot(shot, view) || read.revision === null}
                busy={active.has(shot.id)} checkBusy={() => isResourceBusy(task, location.project, shot.id)}
                onRestore={() => refreshAfterWrite(location.project, t, { scope: { episodes: location.episode === null ? [] : [location.episode] } })} />
            </div>
          )}
          {compare !== "off" && canCompare && (
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <VersionPick label="A" value={a} versions={ordered} onChange={(v) => setPick("a", v)} />
              <VersionPick label="B" value={b} versions={ordered} onChange={(v) => setPick("b", v)} />
            </div>
          )}
          <div className="relative flex min-h-0 flex-1 gap-2">
            {!urlA ? (
              !retry && <p className="m-auto text-sm text-muted-foreground">
                {shot && (!versions.list || waitingForVideo) ? t("common:loading")
                  : t(media === "video" ? "shots_no_video" : "shots_no_image")}
              </p>
            ) : media === "video" ? (
              compare === "side" && urlB ? (
                <>
                  <Pane tag="A"><ShotClip src={urlA} /></Pane>
                  <Pane tag="B"><ShotClip src={urlB} /></Pane>
                </>
              ) : (
                <Pane><ShotClip src={urlA} previewRef={previewRef} /></Pane>
              )
            ) : compare === "side" && urlB ? (
              <>
                <Pane tag="A"><Zoomable src={urlA} view={zoom} onView={setZoom} /></Pane>
                <Pane tag="B"><Zoomable src={urlB} view={zoom} onView={setZoom} /></Pane>
              </>
            ) : compare === "slide" && urlB ? (
              <Slider a={urlA} b={urlB} view={zoom} onView={setZoom} />
            ) : (
              <Pane><Zoomable src={urlA} view={zoom} onView={setZoom} /></Pane>
            )}
            <Button size="icon" variant="secondary" className="glass-media absolute top-1/2 left-2 -translate-y-1/2"
              aria-label={t("studio_glass_dock_prev")} disabled={index <= 0} onClick={() => flip(-1)}><ChevronLeft aria-hidden /></Button>
            <Button size="icon" variant="secondary" className="glass-media absolute top-1/2 right-2 -translate-y-1/2"
              aria-label={t("studio_glass_dock_next")} disabled={index < 0 || index >= read.shots.length - 1} onClick={() => flip(1)}><ChevronRight aria-hidden /></Button>
          </div>
          <p className="shrink-0 text-xs text-muted-foreground">{t(media === "video" ? "shots_viewer_video_hint" : "shots_viewer_hint")}</p>
          </div>
        </DialogBody>
      </DialogContent>
    </Dialog>
  );
}

/** 原始尺寸：按当前适配后的显示宽度换算到图片自身像素。 */
function actualScale() {
  const image = document.querySelector<HTMLImageElement>("[data-shot-viewer-image]");
  if (!image || !image.naturalWidth || !image.clientWidth || !image.clientHeight) return 1;
  // 适应窗口时图片按 object-contain 铺满容器，实际显示宽度取两边较紧的一边。
  const shown = Math.min(image.clientWidth, (image.clientHeight * image.naturalWidth) / image.naturalHeight);
  return clamp(image.naturalWidth / shown);
}

export function useVersions(project: string, resource: "storyboards" | "videos" | "reference_videos", id: string | null) {
  const [state, setState] = useState<{ key: string; list: VersionInfo[] | null } | null>(null);
  const [attempt, setAttempt] = useState(0);
  const key = `${project}:${resource}:${id}`;
  const revision = useProjectsStore((s) => s.projectSnapshotRevisions[project]);
  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    API.getVersions(project, resource, id, { signal: controller.signal })
      .then((res) => {
        if (!controller.signal.aborted) setState({ key, list: [...res.versions].sort((x, y) => y.version - x.version) });
      })
      .catch(() => {
        if (!controller.signal.aborted) setState({ key, list: null });
      });
    return () => controller.abort();
  }, [id, key, project, resource, revision, attempt]);
  const current = state?.key === key ? state : null;
  const retry = current?.list === null ? () => {
    setState(null);
    setAttempt((n) => n + 1);
  } : undefined;
  return { list: current?.list, retry };
}

export function VersionReadFailure({ retry }: { retry: () => void }) {
  const { t } = useTranslation("dashboard");
  return (
    <div role="alert" className="flex items-center gap-2 text-sm">
      {t("history_versions")} · {t("common:load_failed")}
      <Button size="sm" variant="secondary" onClick={retry}>{t("common:retry")}</Button>
    </div>
  );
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

/** 预览和查看器只在展示同一当前片段时交接进度，历史版本独立播放。 */
export function ShotClip({ src, videoRef, covered = false, previewRef }: {
  src: string;
  videoRef?: React.RefObject<HTMLVideoElement | null>;
  covered?: boolean;
  previewRef?: React.RefObject<HTMLVideoElement | null>;
}) {
  const local = useRef<HTMLVideoElement>(null);
  const ref = videoRef ?? local;
  useLayoutEffect(() => {
    const video = ref.current;
    if (!video || covered) return;
    const preview = previewRef?.current;
    const pause = () => video.pause();
    document.addEventListener("visibilitychange", pause);
    return () => {
      document.removeEventListener("visibilitychange", pause);
      pause();
      if (preview && preview.src === video.src && video.readyState >= HTMLMediaElement.HAVE_METADATA) {
        preview.currentTime = video.currentTime;
      }
    };
  }, [ref, src, covered, previewRef]);
  const sync = (video: HTMLVideoElement) => {
    const preview = previewRef?.current;
    if (preview && preview.src === video.src) video.currentTime = preview.currentTime;
  };
  // eslint-disable-next-line jsx-a11y/media-has-caption -- 单镜片段与历史版本的原始媒体；对白字幕在成片读取器里叠加
  return <video ref={ref} key={src} src={src} onLoadedMetadata={(event) => sync(event.currentTarget)} controls playsInline className="size-full object-contain" />;
}

/** 缩放与平移只经 CSS 变量传给样式类，对比时两张图共用同一组值。 */
const PANNED = "translate-x-(--pan-x) translate-y-(--pan-y) scale-(--pan-scale)";

function Pane({ tag, children }: { tag?: string; children: ReactNode }) {
  return (
    <div className="surface-media relative flex min-h-0 min-w-0 flex-1 items-center justify-center overflow-hidden rounded-lg">
      {children}
      {tag && <span className="glass-media absolute top-2 left-2 rounded px-1.5 text-xs font-semibold">{tag}</span>}
    </div>
  );
}

function usePan(view: View, onView: (view: View) => void) {
  const drag = useRef<{ pointerId: number; x: number; y: number; from: View } | null>(null);
  const end = (event: ReactPointerEvent) => {
    if (drag.current?.pointerId === event.pointerId) drag.current = null;
  };
  return {
    onWheel: (event: WheelEvent) => onView({ ...view, scale: clamp(view.scale * Math.exp(-event.deltaY * 0.0015)) }),
    onPointerDown: (event: ReactPointerEvent) => {
      if (event.button !== 0 || drag.current) return;
      event.currentTarget.setPointerCapture(event.pointerId);
      drag.current = { pointerId: event.pointerId, x: event.clientX, y: event.clientY, from: view };
    },
    onPointerMove: (event: ReactPointerEvent) => {
      const start = drag.current;
      if (start?.pointerId === event.pointerId) onView({ ...start.from, x: start.from.x + event.clientX - start.x, y: start.from.y + event.clientY - start.y });
    },
    onPointerUp: end,
    onPointerCancel: end,
    onLostPointerCapture: end,
  };
}

function Zoomable({ src, view, onView }: { src: string; view: View; onView: (view: View) => void }) {
  const pan = usePan(view, onView);
  const vars = { "--pan-x": `${view.x}px`, "--pan-y": `${view.y}px`, "--pan-scale": `${view.scale}` } as CSSProperties;
  return (
    <div {...pan} style={vars} className="flex size-full cursor-grab touch-none items-center justify-center active:cursor-grabbing">
      <img data-shot-viewer-image src={src} alt="" draggable={false} className={cn(PANNED, "size-full object-contain select-none")} />
    </div>
  );
}

function Slider({ a, b, view, onView }: { a: string; b: string; view: View; onView: (view: View) => void }) {
  const { t } = useTranslation("dashboard");
  const [split, setSplit] = useState(50);
  const pan = usePan(view, onView);
  const layer = "absolute inset-0 flex items-center justify-center";
  const image = cn(PANNED, "size-full object-contain select-none");
  // 两层铺满同一容器，裁切与分隔线都按容器宽度计算，图片缩放平移后仍对齐。
  const vars = {
    "--pan-x": `${view.x}px`,
    "--pan-y": `${view.y}px`,
    "--pan-scale": `${view.scale}`,
    "--split": `${split}%`,
    "--split-rest": `${100 - split}%`,
  } as CSSProperties;
  return (
    <div className="surface-media relative flex min-h-0 flex-1 flex-col overflow-hidden rounded-lg">
      <div {...pan} style={vars} className="relative min-h-0 flex-1 cursor-grab touch-none active:cursor-grabbing">
        <div className={layer}><img src={b} alt="" draggable={false} className={image} /></div>
        <div className={cn(layer, "[clip-path:inset(0_var(--split-rest)_0_0)]")}>
          <img data-shot-viewer-image src={a} alt="" draggable={false} className={image} />
        </div>
        <span aria-hidden className="pointer-events-none absolute inset-y-0 left-(--split) w-0.5 bg-primary" />
        <span className="glass-media absolute top-2 left-2 rounded px-1.5 text-xs font-semibold">A</span>
        <span className="glass-media absolute top-2 right-2 rounded px-1.5 text-xs font-semibold">B</span>
      </div>
      <input type="range" min={0} max={100} value={split} aria-label={t("shots_viewer_split")}
        onChange={(event) => setSplit(Number(event.target.value))} className="m-2 shrink-0" />
    </div>
  );
}
