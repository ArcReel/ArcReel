import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Check, Maximize2, X } from "lucide-react";
import { cn } from "cn";
import { API } from "@/api";
import { SortableHandle, SortableItem, SortableList, type SortableMove } from "@/components/shared/sortable/SortableList";
import { CrossfadeImage } from "@/components/studio/shared/CrossfadeImage";
import { Button } from "@/components/ui/button";
import { useIsMobile } from "@/hooks/useIsMobile";
import { useProjectsStore } from "@/stores/projects-store";
import { aspectValue, previewAspect } from "@/utils/preview-aspect";
import { useCanvasAgentMarkers, type AgentMarker } from "../agent/useCanvasAgentMarkers";
import { resolveRemainingSeconds } from "../shared/DraftBadge";
import { useStudio, useStudioProject } from "../studio-context";
import { useStudioScrollMemory, useStudioStore } from "../studio-store";
import { isFiltered, matchesShot, shotsViewKey, useShotsView, type EpisodeScriptRead, type ShotFacts, type ShotsView } from "./episode-shots";
import { ShotBatchBar } from "./ShotBatchBar";
import { InsertShot, ShotMarks, useShotOrder } from "./ShotFilmstripDock";
import { ShotFilterControls } from "./ShotFilter";
import { ShotPresence } from "./ShotPresence";

const GRID_WINDOW_THRESHOLD = 40;
const GRID_OVERSCAN_ROWS = 2;
const GRID_GAP_PX = 12;
const GRID_PADDING_X_PX = 24;
const GRID_FOOTER_AND_BORDER_PX = 26;
const identityId = (id: string) => id;

function rootFontSizePx(): number {
  if (typeof document === "undefined" || typeof getComputedStyle !== "function") return 16;
  const parsed = Number.parseFloat(getComputedStyle(document.documentElement).fontSize);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 16;
}

/**
 * 全集网格：只盖住舞台。点「选择」后才出现勾选；批量生成仅处理勾选的镜头。
 */
export function ShotGrid({ read, open = true, instant }: { read: EpisodeScriptRead; open?: boolean; instant?: boolean }) {
  return (
    <ShotPresence className="shot-grid absolute inset-0 z-sticky" instant={instant}>
      {open && <GridContent read={read} />}
    </ShotPresence>
  );
}

interface GridTileProps {
  shot: ShotFacts;
  thumbUrl: string | null;
  aspectStyle: string;
  selecting: boolean;
  checked: boolean;
  selected: boolean;
  marker?: AgentMarker;
  sortDisabled: boolean;
  onActivate: (id: string) => void;
}

const GridTile = memo(function GridTile({
  shot,
  thumbUrl,
  aspectStyle,
  selecting,
  checked,
  selected,
  marker,
  sortDisabled,
  onActivate,
}: GridTileProps) {
  const { t } = useTranslation("dashboard");
  const draft = shot.video && shot.status?.current_video_role === "draft" ? shot.status : null;
  const status = draft?.current_video_draft_status;
  const remaining = status === "expiring_soon" ? resolveRemainingSeconds(draft?.current_video_draft_expires_at) : null;
  const expired = status === "expired" || status === "invalidated";
  const warning = status === "expiring_soon" || status === "incompatible";
  const activity = shot.task?.status === "failed" ? t("shots_failed")
    : shot.status?.storyboard_status === "stale" ? t("shots_prompt_changed")
    : shot.task?.status === "running" ? t("shots_generating")
    : shot.task?.status === "queued" ? t("shots_queued") : null;

  return (
    <SortableItem id={shot.id} className="group min-w-0">
      <button
        type="button"
        data-shot-id={shot.id}
        {...(selecting ? { role: "checkbox", "aria-checked": checked } : { "aria-pressed": selected })}
        aria-label={shot.id}
        onClick={() => onActivate(shot.id)}
        className={cn(
          "sg-tile relative flex w-full flex-col overflow-hidden rounded-lg border border-border bg-card text-left outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
          shot.task?.status === "failed" ? "ring-1 ring-destructive" : shot.status?.storyboard_status === "stale" && "ring-1 ring-warn",
          (selecting ? checked : selected) && "border-primary ring-2 ring-primary",
        )}
      >
        <span className="relative flex w-full items-center justify-center overflow-hidden bg-muted" style={{ aspectRatio: aspectStyle }}>
          <CrossfadeImage
            src={thumbUrl}
            alt=""
            className="object-contain"
            loading="lazy"
            fallback={<span className="line-clamp-3 px-2 text-xs text-muted-foreground wrap-anywhere">{shot.excerpt}</span>}
          />
          <ShotMarks shot={shot} marker={marker} />
          {selecting && (
            <span className={cn("absolute top-1.5 left-1.5 grid size-5 place-items-center rounded-md border border-white/55 bg-black/45 text-white shadow-xs", checked && "border-primary bg-primary")}>
              {checked && <Check className="size-3.5 stroke-[2.5]" />}
            </span>
          )}
        </span>
        <span className="flex w-full items-center gap-1 px-2 py-1 text-xs">
          <span className="font-mono font-semibold max-md:truncate">{shot.id}</span>
          <span className={cn(
            "ml-auto inline-flex items-center gap-1 truncate text-muted-foreground",
            draft && !activity && (expired ? "text-destructive" : warning ? "text-warn" : "text-foreground/80"),
          )}>
            {draft && !activity && (
              <span aria-hidden className={cn("size-1.5 shrink-0 rounded-full", expired || warning ? "bg-current" : "bg-amber-500")} />
            )}
            <span className="truncate">
              {activity ?? (!draft ? t(shot.video ? "shots_badge_video" : shot.image ? "shots_badge_image" : "shots_pending")
                : status === "invalidated" ? t("video_draft_badge_invalidated")
                : status === "incompatible" ? t("video_draft_badge_incompatible")
                : expired ? t("shots_badge_video_draft_expired")
                : remaining ? t("shots_badge_video_hours", { hours: Math.ceil(remaining / 3600) })
                : t("shots_badge_video_draft"))}
            </span>
          </span>
        </span>
      </button>
      {!sortDisabled && (
        <span className="shot-grip glass-media absolute top-1 left-1 rounded-md [@media(hover:hover)_and_(pointer:fine)]:opacity-0 focus-within:opacity-100 group-hover:opacity-100">
          <SortableHandle label={t("shots_reorder", { id: shot.id })} />
        </span>
      )}
    </SortableItem>
  );
});

function computeGridMetrics(
  viewportWidth: number,
  mobile: boolean,
  large: boolean,
  portrait: boolean,
  aspectVal: number,
  fontPx: number,
) {
  const innerWidth = Math.max(200, viewportWidth - GRID_PADDING_X_PX);
  const minCardPx = (portrait ? 7 : 11) * (large ? 1.6 : 1) * fontPx;
  const colCount = mobile
    ? large ? 1 : 2
    : Math.max(1, Math.floor((innerWidth + GRID_GAP_PX) / (minCardPx + GRID_GAP_PX)));
  const cardWidth = (innerWidth - GRID_GAP_PX * (colCount - 1)) / colCount;
  const mediaHeight = cardWidth / Math.max(0.25, aspectVal);
  const rowStride = Math.max(64, Math.round(mediaHeight + GRID_FOOTER_AND_BORDER_PX + GRID_GAP_PX));
  return { colCount, rowStride };
}

function GridContent({ read }: { read: EpisodeScriptRead }) {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const mobile = useIsMobile();
  const agentMarkers = useCanvasAgentMarkers();
  const [view, updateView] = useShotsView();
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);

  const visible = useMemo(
    () => read.shots.filter((shot) => matchesShot(shot, { filter: view.filter, query: view.query })),
    [read.shots, view.filter, view.query],
  );
  const visibleIds = useMemo(() => visible.map((shot) => shot.id), [visible]);
  const [large, setLarge] = useState(false);
  const { sortDisabled, move } = useShotOrder(read);
  const aspect = previewAspect(useStudioProject());
  const aspectStyle = useMemo(() => aspect.replace(":", "/"), [aspect]);
  const aspectVal = aspectValue(aspect);
  const portrait = aspectVal < 1;
  const columns = mobile
    ? large ? "1fr" : "repeat(2,minmax(0,1fr))"
    : `repeat(auto-fill,minmax(min(100%,${(portrait ? 7 : 11) * (large ? 1.6 : 1)}rem),1fr))`;
  const duration = useMemo(
    () => read.shots.reduce((sum, shot) => sum + (shot.row.duration_seconds ?? 0), 0),
    [read.shots],
  );
  const selected = location.selection?.kind === "shot" ? location.selection.shot_id : null;
  const picked = useMemo(() => new Set(view.picked), [view.picked]);
  // 勾选存在视图状态里，返回原处、排序或删镜后按当前剧本过滤并保持剧本顺序再交给估算。
  const pickedIds = useMemo(() => {
    return read.shots.filter((shot) => picked.has(shot.id)).map((shot) => shot.id);
  }, [read.shots, picked]);

  const scrollKey = `shots.grid:${location.episode}`;
  const rememberScroll = useStudioScrollMemory<HTMLDivElement>(scrollKey);
  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  const scrollRef = useCallback(
    (node: HTMLDivElement | null) => {
      scrollContainerRef.current = node;
      rememberScroll(node);
    },
    [rememberScroll],
  );

  const [restoring] = useState(() => !!useStudioStore.getState().pendingScroll[scrollKey]);
  const fontPx = useMemo(() => rootFontSizePx(), []);
  const windowed = visible.length > GRID_WINDOW_THRESHOLD;
  const [viewportSize, setViewportSize] = useState(() => ({
    width: mobile ? 360 : 1200,
    height: 800,
  }));
  const { colCount, rowStride } = useMemo(
    () => computeGridMetrics(viewportSize.width, mobile, large, portrait, aspectVal, fontPx),
    [viewportSize.width, mobile, large, portrait, aspectVal, fontPx],
  );

  const [topRow, setTopRow] = useState(() => {
    if (restoring || !windowed) return 0;
    const targetShot = new URLSearchParams(window.location.search).get("shot") ?? selected;
    if (!targetShot) return 0;
    const idx = visible.findIndex((s) => s.id === targetShot);
    if (idx < 0) return 0;
    const row = Math.floor(idx / colCount);
    return row > 2 ? Math.max(0, row - 1) : 0;
  });
  const [draggingId, setDraggingId] = useState<string | null>(null);

  const rowStrideRef = useRef(rowStride);
  const moveRef = useRef(move);
  const initialRevealRef = useRef({ visible, windowed, colCount, rowStride, selected });
  const actionRef = useRef({ location, go, selecting: view.selecting, shots: read.shots, episode: location.episode });
  useLayoutEffect(() => {
    rowStrideRef.current = rowStride;
    moveRef.current = move;
    initialRevealRef.current = { visible, windowed, colCount, rowStride, selected };
    actionRef.current = { location, go, selecting: view.selecting, shots: read.shots, episode: location.episode };
  });

  useEffect(() => {
    const node = scrollContainerRef.current;
    if (!node || !windowed || typeof ResizeObserver === "undefined") return;
    const sync = () => {
      if (node.clientWidth > 0 && node.clientHeight > 0) {
        setViewportSize((prev) =>
          Math.abs(prev.width - node.clientWidth) < 2 && Math.abs(prev.height - node.clientHeight) < 2
            ? prev
            : { width: node.clientWidth, height: node.clientHeight },
        );
      }
      const nextRow = Math.floor(node.scrollTop / Math.max(1, rowStrideRef.current));
      setTopRow((prev) => (prev === nextRow ? prev : nextRow));
    };
    const observer = new ResizeObserver(sync);
    observer.observe(node);
    return () => observer.disconnect();
  }, [windowed]);

  const handleScroll = useCallback(() => {
    if (!windowed) return;
    const node = scrollContainerRef.current;
    if (!node) return;
    const nextRow = Math.floor(node.scrollTop / Math.max(1, rowStrideRef.current));
    setTopRow((prev) => (prev === nextRow ? prev : nextRow));
  }, [windowed]);

  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    heading.current?.focus({ preventScroll: true });
    // 长集打开时把当前镜头滚进视野，不必从顶部找起。
    const { visible: currentVisible, windowed: isWindowed, colCount: cols, rowStride: stride, selected: currentSelected } =
      initialRevealRef.current;
    const shot = new URLSearchParams(window.location.search).get("shot") ?? currentSelected;
    if (shot && !restoring) {
      const box = scrollContainerRef.current;
      const idx = currentVisible.findIndex((item) => item.id === shot);
      if (isWindowed && box && idx >= 0) {
        const row = Math.floor(idx / cols);
        if (row > 2) box.scrollTop = Math.max(0, (row - 1) * stride);
      } else {
        heading.current?.closest("section")?.querySelector(`ul [data-shot-id="${CSS.escape(shot)}"]`)?.scrollIntoView({ block: "nearest" });
      }
    }
    return () => {
      // 焦点随网格一起消失时（落回 body）才接管：落到胶片条上的当前镜头，没有则回到打开网格的位置。
      requestAnimationFrame(() => {
        if (document.activeElement && document.activeElement !== document.body) return;
        const currentShot = new URLSearchParams(window.location.search).get("shot");
        const tile = currentShot
          ? document.querySelector<HTMLElement>(`[data-testid="shot-strip-scroll"] [data-shot-id="${CSS.escape(currentShot)}"]`)
          : null;
        (tile ?? (opener?.isConnected ? opener : null))?.focus({ preventScroll: true });
      });
    };
  }, [restoring]);

  const handleActivate = useCallback(
    (id: string) => {
      const { location: currentLoc, go: navigateTo, selecting, shots, episode } = actionRef.current;
      if (selecting) {
        const stored = useStudioStore.getState().viewState[shotsViewKey(episode)] as ShotsView | undefined;
        const next = new Set(stored?.picked ?? []);
        if (next.has(id)) next.delete(id);
        else next.add(id);
        // 按本集顺序保存，估算与交接的清单顺序与画面一致。
        updateView({ picked: shots.map((shot) => shot.id).filter((key) => next.has(key)) });
      } else {
        navigateTo({ ...currentLoc, selection: { kind: "shot", shot_id: id } });
        updateView({ grid: false });
      }
    },
    [updateView],
  );

  const handleMove = useCallback((next: SortableMove<string>) => {
    void moveRef.current(next);
  }, []);

  const draggingRow = useMemo(() => {
    if (!draggingId) return -1;
    const idx = visible.findIndex((shot) => shot.id === draggingId);
    return idx >= 0 ? Math.floor(idx / colCount) : -1;
  }, [visible, draggingId, colCount]);

  const totalRows = Math.ceil(visible.length / colCount);
  const visibleRowCount = Math.max(1, Math.ceil(viewportSize.height / rowStride));
  const clampedTopRow = Math.min(topRow, Math.max(0, totalRows - 1));
  let startRow = windowed ? Math.max(0, clampedTopRow - GRID_OVERSCAN_ROWS) : 0;
  let endRow = windowed ? Math.min(totalRows, clampedTopRow + visibleRowCount + GRID_OVERSCAN_ROWS) : totalRows;
  if (windowed && draggingRow >= 0) {
    startRow = Math.min(startRow, draggingRow);
    endRow = Math.max(endRow, draggingRow + 1);
  }
  const startIdx = windowed ? startRow * colCount : 0;
  const endIdx = windowed ? Math.min(visible.length, endRow * colCount) : visible.length;
  const windowedShots = windowed ? visible.slice(startIdx, endIdx) : visible;
  const topPadPx = windowed ? startRow * rowStride : 0;
  const bottomPadPx = windowed ? Math.max(0, (totalRows - endRow) * rowStride) : 0;

  return (
    <section
      data-testid="shot-grid"
      aria-labelledby="shot-grid-title"
      className="surface-island flex size-full flex-col"
    >
      <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-border px-3 py-2">
        <h3 id="shot-grid-title" ref={heading} tabIndex={-1} className="mr-auto text-sm font-semibold outline-none">
          {t("shots_grid_open")} <span className="font-mono text-xs text-muted-foreground">{duration}s</span>
        </h3>
        <ShotFilterControls read={read} />
        <Button size="sm" variant="ghost" aria-pressed={large} onClick={() => setLarge(!large)}>
          <Maximize2 />{t(large ? "shots_grid_reset" : "shots_grid_enlarge")}
        </Button>
        <Button size="sm" variant={view.selecting ? "secondary" : "default"} onClick={() => updateView({ selecting: !view.selecting, picked: [] })}>
          {t(view.selecting ? "shots_select_done" : "shots_select")}
        </Button>
        <Button
          size="icon-sm"
          variant="ghost"
          aria-label={t("shots_grid_close")}
          title={t("shots_grid_close")}
          onClick={() => updateView({ grid: false, selecting: false, picked: [] })}
        >
          <X aria-hidden />
        </Button>
      </div>
      <div className="flex items-center justify-between px-3 pt-2 max-md:flex-wrap text-xs text-muted-foreground">
        {t(view.selecting ? "shots_grid_picking" : isFiltered(view) ? "shots_grid_filtered" : "shots_grid_browse")}
        {!view.selecting ? <InsertShot read={read} label /> : (() => {
          const allPicked = visible.length > 0 && visible.every((shot) => picked.has(shot.id));
          return (
            <Button
              size="sm"
              variant="ghost"
              disabled={!visible.length}
              onClick={() => updateView({ picked: allPicked ? [] : visible.map((shot) => shot.id) })}
            >
              {allPicked ? t("shots_select_clear") : t("shots_select_all_shown", { count: visible.length })}
            </Button>
          );
        })()}
      </div>
      <div ref={scrollRef} onScroll={handleScroll} className="relative min-h-0 flex-1 overflow-y-auto p-3">
        {visible.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t("shots_no_results")}</p>
        ) : (
          <SortableList
            orientation="grid"
            disabled={sortDisabled}
            ids={visibleIds}
            getName={identityId}
            onMove={handleMove}
            onActiveChange={setDraggingId}
          >
            <ul
              className="grid gap-3"
              style={
                windowed
                  ? { gridTemplateColumns: columns, paddingTop: topPadPx, paddingBottom: bottomPadPx }
                  : { gridTemplateColumns: columns }
              }
            >
              {windowedShots.map((shot) => {
                const thumbUrl = shot.thumbnail
                  ? API.getFileUrl(location.project, shot.thumbnail, fingerprint(shot.thumbnail), { width: 320 })
                  : null;
                return (
                  <GridTile
                    key={shot.id}
                    shot={shot}
                    thumbUrl={thumbUrl}
                    aspectStyle={aspectStyle}
                    selecting={view.selecting}
                    checked={picked.has(shot.id)}
                    selected={shot.id === selected}
                    marker={agentMarkers.get(shot.id)}
                    sortDisabled={sortDisabled}
                    onActivate={handleActivate}
                  />
                );
              })}
            </ul>
          </SortableList>
        )}
      </div>
      <ShotPresence className="shot-batch mx-2.5 mb-2.5 flex max-h-[60%] shrink-0 flex-col">
        {view.selecting && <ShotBatchBar picked={pickedIds} read={read} />}
      </ShotPresence>
    </section>
  );
}
