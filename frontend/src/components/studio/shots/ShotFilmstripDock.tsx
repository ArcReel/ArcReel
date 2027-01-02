import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type MutableRefObject } from "react";
import { useTranslation } from "react-i18next";
import { Bot, Film, LayoutGrid, Plus } from "lucide-react";
import { cn } from "cn";
import { API } from "@/api";
import type { ScriptEditOperation } from "@/api/types";
import { SortableHandle, SortableItem, SortableList, type SortableMove } from "@/components/shared/sortable/SortableList";
import { CrossfadeImage } from "@/components/studio/shared/CrossfadeImage";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { composerDraftKey, useAssistantStore } from "@/stores/assistant-store";
import { useProjectsStore } from "@/stores/projects-store";
import { aspectValue, previewAspect } from "@/utils/preview-aspect";
import { CanvasAgentMarker } from "../agent/CanvasAgentMarker";
import { useCanvasAgentMarkers, type AgentMarker } from "../agent/useCanvasAgentMarkers";
import { NEW_SESSION } from "../agent/useStudioSessionRoute";
import { blank } from "../script/content";
import { useStudio, useStudioProject } from "../studio-context";
import { buildStudioPath } from "../studio-location";
import { useStudioScrollMemory, useStudioStore } from "../studio-store";
import { isFiltered, matchesShot, useShotsView, type EpisodeScriptRead, type ShotFacts } from "./episode-shots";
import { editShotOrder, isDirty, isShotDraftPending, shotDraftKey, useShotDrafts } from "./shot-draft";
import { ShotFilterControls } from "./ShotFilter";
import { stripDimensionsRem, stripStyle, useStripSize } from "./strip-size";

const FILMSTRIP_WINDOW_THRESHOLD = 40;
const FILMSTRIP_OVERSCAN = 8;
const identityId = (id: string) => id;

function rootFontSizePx(): number {
  if (typeof document === "undefined" || typeof getComputedStyle !== "function") return 16;
  const parsed = Number.parseFloat(getComputedStyle(document.documentElement).fontSize);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 16;
}

export function useShotAgent() {
  const { location, openFocus } = useStudio();
  return (id: string, prompt: string) => {
    if (!location.episode) return;
    const assistant = useAssistantStore.getState();
    const key = composerDraftKey(location.project, location.session === NEW_SESSION ? null : location.session ?? null);
    if (!assistant.composerDrafts[key]?.text.trim()) {
      assistant.setComposerReference(key, { kind: "shot", episode_id: location.episode, shot_id: id });
    }
    if (!location.session) assistant.setIsDraftSession(true);
    assistant.setInput([assistant.input, prompt].filter(Boolean).join("\n"));
    openFocus({ kind: "session", session_id: location.session ?? NEW_SESSION });
  };
}

export function useShotOrder(read: EpisodeScriptRead) {
  const { location, go } = useStudio();
  const locationRef = useRef(location);
  useEffect(() => { locationRef.current = location; }, [location]);
  const [view, update] = useShotsView();
  const [busy, setBusy] = useState(false);
  const index = read.shots.findIndex((shot) => location.selection?.kind === "shot" && shot.id === location.selection.shot_id);
  const shot = read.shots[index];
  const { project, episode } = location;
  const draft = useShotDrafts((s) => shot && episode ? s.drafts[shotDraftKey({ project, episode, id: shot.id })] : undefined);
  const { file, revision } = read;
  const disabled = busy || !episode || !file || revision === null || isDirty(draft) || isShotDraftPending(draft);
  const write = async (operation: ScriptEditOperation) => {
    if (disabled) return;
    const originShotId = location.selection?.kind === "shot" ? location.selection.shot_id : null;
    setBusy(true);
    try {
      const outcome = await editShotOrder(project, episode, file, revision, operation);
      if (!outcome || outcome.refreshed === "failed" || operation.op === "move_after") return;
      const latest = locationRef.current;
      const latestShotId = latest.selection?.kind === "shot" ? latest.selection.shot_id : null;
      if (latest.project !== project || latest.episode !== episode || latestShotId !== originShotId) return;
      const id = operation.op === "remove" ? (read.shots[index + 1] ?? read.shots[index - 1])?.id
        : outcome.result.affected_ids.find((item) => !read.shots.some((row) => row.id === item));
      update({ grid: false, selecting: false, picked: [], query: "", filter: "all" });
      go({ ...latest, selection: id ? { kind: "shot", shot_id: id } : null });
    } finally { setBusy(false); }
  };
  const insert = (position: "before" | "after" | "copy") => {
    const item = blank(read.kind);
    if (position === "copy" && shot) {
      for (const field of [...Object.keys(item), "image_model", "video_model", "note"]) {
        if (field in shot.row) item[field] = shot.row[field];
      }
    }
    const after = position === "before" ? read.shots[index - 1] : shot ?? read.shots.at(-1);
    return write({ op: "insert_after", after_id: after?.id ?? null, item });
  };
  const move = ({ id, to, ids }: SortableMove<string>) => write({ op: "move_after", id, after_id: ids[to - 1] ?? null });
  return { disabled, sortDisabled: disabled || isFiltered(view) || view.selecting, move, insert, write, shot };
}

export function InsertShot({ read, label = false }: { read: EpisodeScriptRead; label?: boolean }) {
  const { t } = useTranslation("dashboard");
  const { disabled, insert, shot } = useShotOrder(read);
  const [open, setOpen] = useState(false);
  const agent = useShotAgent();
  const { location } = useStudio();
  return <Popover open={open} onOpenChange={setOpen}>
    <PopoverTrigger render={<Button disabled={disabled} aria-label={t("shots_insert")} variant="ghost" size={label ? "sm" : "icon-sm"} />}>
      <Plus />{label && t("shots_insert")}
    </PopoverTrigger>
    <PopoverContent align="end" className="glass-surface w-auto overflow-hidden rounded-xl p-0">
      <div className="grid overflow-y-auto p-1.5">
        {(["after", "before"] as const).map((pos) => <Button key={pos} variant="ghost" className="justify-start"
          onClick={() => { setOpen(false); void insert(pos); }}>{t(`shots_insert_${pos}`)}</Button>)}
        <hr className="my-1" />
        <Button variant="ghost" disabled={!shot} onClick={() => {
          setOpen(false);
          agent(shot.id, t("shots_insert_request", { id: shot.id, episode: location.episode }));
        }}><Bot />{t("shots_insert_agent")}</Button>
      </div>
    </PopoverContent>
  </Popover>;
}

export function taskPercent(shot: ShotFacts) {
  const percentage = shot.task?.progress?.percent ?? shot.task?.result?.progress_percent;
  return typeof percentage === "number" ? Math.min(100, Math.max(0, Math.round(percentage))) : undefined;
}

export const ShotMarks = memo(function ShotMarks({ shot, marker }: { shot: ShotFacts; marker?: AgentMarker }) {
  const task = shot.task;
  const dot = task?.status === "failed" ? "bg-destructive" : shot.status?.storyboard_status === "stale" ? "bg-amber-400"
    : task?.status === "queued" ? "border border-white" : "";
  const agentActive = task?.source === "agent" && (task.status === "queued" || task.status === "running");
  return <>
    {dot && <span className={cn("absolute top-1 right-1 size-2 max-md:top-5 max-md:right-auto max-md:left-1 rounded-full ring-1 ring-black/30", dot)} />}
    {(marker || agentActive || shot.video) && <span className="absolute top-1 left-1 flex items-center gap-0.5">
      <CanvasAgentMarker status={marker ?? (agentActive ? "active" : undefined)} />
      {shot.video && <Film className="glass-media size-3.5 rounded p-0.5" />}
    </span>}
    {task?.status === "running" && <progress max={100} value={taskPercent(shot)} className="absolute inset-x-0 bottom-0 h-1 w-full accent-primary" />}
  </>;
});

interface FilmstripTileProps {
  shot: ShotFacts;
  thumbUrl: string | null;
  selected: boolean;
  marker?: AgentMarker;
  sortDisabled: boolean;
  reorderLabel: string;
  onSelect: (id: string) => void;
  revealRef?: (button: HTMLButtonElement | null) => void;
}

const FilmstripTile = memo(function FilmstripTile({
  shot,
  thumbUrl,
  selected,
  marker,
  sortDisabled,
  reorderLabel,
  onSelect,
  revealRef,
}: FilmstripTileProps) {
  return (
    <SortableItem id={shot.id} className="group shrink-0">
      <button
        type="button"
        data-shot-id={shot.id}
        aria-pressed={selected}
        aria-label={shot.id}
        title={shot.id + " · " + shot.excerpt}
        ref={revealRef}
        onClick={() => onSelect(shot.id)}
        className={cn(
          "sg-tile relative flex h-(--strip-h) w-(--strip-w) items-center justify-center overflow-hidden rounded-lg bg-muted",
          selected && "ring-2 ring-primary ring-offset-1 ring-offset-background",
        )}
      >
        <CrossfadeImage
          src={thumbUrl}
          alt=""
          className="object-cover"
          loading="lazy"
          fallback={<span className="line-clamp-2 px-1 text-xs text-muted-foreground wrap-anywhere">{shot.excerpt}</span>}
        />
        <span className="glass-media absolute bottom-1 left-1 max-w-[calc(100%-0.5rem)] truncate rounded px-1 font-mono text-[10px] tracking-tight">
          {shot.id}
        </span>
        <ShotMarks shot={shot} marker={marker} />
      </button>
      {!sortDisabled && (
        <span className="shot-grip glass-media absolute top-0 left-0 rounded-md [@media(hover:hover)_and_(pointer:fine)]:opacity-0 focus-within:opacity-100 group-hover:opacity-100">
          <SortableHandle label={reorderLabel} />
        </span>
      )}
    </SortableItem>
  );
});

export function ShotFilmstripDock({ read, paused = false }: { read: EpisodeScriptRead; paused?: boolean }) {
  const { t } = useTranslation("dashboard");
  const savedScrollLeftRef = useRef(0);

  if (paused) {
    // Keep the outer dock slot without mounting hundreds of tiles or subscribing to view updates behind ShotGrid.
    return (
      <section
        aria-label={t("shots_strip")}
        data-testid="shot-strip"
        className="glass-surface mx-2.5 mb-2.5 flex min-w-0 shrink-0 items-center gap-1 rounded-2xl px-2"
      />
    );
  }

  return <ShotFilmstripActive read={read} savedScrollLeftRef={savedScrollLeftRef} />;
}

function ShotFilmstripActive({
  read,
  savedScrollLeftRef,
}: {
  read: EpisodeScriptRead;
  savedScrollLeftRef: MutableRefObject<number>;
}) {
  const { t } = useTranslation("dashboard");
  const { location, layout, go } = useStudio();
  const agentMarkers = useCanvasAgentMarkers();
  const project = useStudioProject();
  const [view, update] = useShotsView();
  const density = useStripSize();
  const { sortDisabled, move } = useShotOrder(read);
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);
  const selected = location.selection?.kind === "shot" ? location.selection.shot_id : null;

  const visible = useMemo(
    () => read.shots.filter((shot) => matchesShot(shot, { filter: view.filter, query: view.query })),
    [read.shots, view.filter, view.query],
  );
  const visibleIds = useMemo(() => visible.map((shot) => shot.id), [visible]);
  const selectedIndex = useMemo(
    () => (selected ? visible.findIndex((shot) => shot.id === selected) : -1),
    [visible, selected],
  );

  const ratio = aspectValue(previewAspect(project));
  const vars = useMemo(() => stripStyle(density.size, layout.stagePx, ratio), [density.size, layout.stagePx, ratio]);
  const fontPx = useMemo(() => rootFontSizePx(), []);
  const { tileWidthPx, stridePx } = useMemo(() => {
    const { width } = stripDimensionsRem(density.size, layout.stagePx, ratio);
    const tileW = width * fontPx;
    const gap = 0.5 * fontPx;
    return { tileWidthPx: tileW, stridePx: tileW + gap };
  }, [density.size, layout.stagePx, ratio, fontPx]);

  const windowed = visible.length > FILMSTRIP_WINDOW_THRESHOLD;
  const [viewportWidth, setViewportWidth] = useState(() => Math.max(320, layout.stagePx || 1200));
  const [scrollAnchorIndex, setScrollAnchorIndex] = useState(() => (selectedIndex > 0 ? Math.max(0, selectedIndex - 2) : 0));
  const [draggingId, setDraggingId] = useState<string | null>(null);

  const strideRef = useRef(stridePx);
  const moveRef = useRef(move);
  const locationRef = useRef(location);
  const goRef = useRef(go);
  useLayoutEffect(() => {
    strideRef.current = stridePx;
    moveRef.current = move;
    locationRef.current = location;
    goRef.current = go;
  });

  const scrollKey = `shots.strip:${location.episode}`;
  const ready = visible.length > 0;
  const container = useRef<HTMLDivElement | null>(null);
  const remember = useStudioScrollMemory<HTMLDivElement>(ready ? scrollKey : null);
  const scrollRef = useCallback(
    (element: HTMLDivElement | null) => {
      container.current = element;
      remember(element);
    },
    [remember],
  );

  // Restore scroll position when returning from ShotGrid (unless scroll memory or explicit shot reveal takes over).
  useLayoutEffect(() => {
    const box = container.current;
    if (!box) return;
    const store = useStudioStore.getState();
    if (store.pendingShotHref || store.pendingScroll[scrollKey]) return;
    if (savedScrollLeftRef.current > 0 && box.scrollLeft === 0) {
      box.scrollLeft = savedScrollLeftRef.current;
    }
  }, [scrollKey, savedScrollLeftRef]);

  useEffect(() => {
    const box = container.current;
    if (!box || !windowed || typeof ResizeObserver === "undefined") return;
    const sync = () => {
      if (box.clientWidth > 0) {
        setViewportWidth((prev) => (Math.abs(prev - box.clientWidth) < 2 ? prev : box.clientWidth));
      }
      const nextIndex = Math.floor(box.scrollLeft / Math.max(1, strideRef.current));
      setScrollAnchorIndex((prev) => (prev === nextIndex ? prev : nextIndex));
    };
    const observer = new ResizeObserver(sync);
    observer.observe(box);
    return () => observer.disconnect();
  }, [windowed]);

  // 选中镜头不在视野时滚进来：深链、刷新后格子就绪时一次，之后每次换镜一次。
  // 先于滚动记忆运行，返回原处与「查看镜头」定位由各自的滚动接管。
  const selectedVisible = selectedIndex >= 0;
  useLayoutEffect(() => {
    const box = container.current;
    if (!selected || !selectedVisible || !box) return;
    const store = useStudioStore.getState();
    if (store.pendingShotHref || store.pendingScroll[scrollKey]) return;
    const behavior = document.documentElement.dataset.sgMotion === "reduce" ? "instant" : "smooth";
    const tile = box.querySelector<HTMLElement>(`[data-shot-id="${CSS.escape(selected)}"]`);
    if (tile) {
      const outer = box.getBoundingClientRect();
      const inner = tile.getBoundingClientRect();
      if (!outer.width || box.scrollWidth <= box.clientWidth) return;
      box.scrollTo({
        behavior,
        left: box.scrollLeft + inner.left - outer.left - (outer.width - inner.width) / 2,
      });
      return;
    }
    if (!box.clientWidth || box.scrollWidth <= box.clientWidth) return;
    const targetLeft = Math.max(0, selectedIndex * stridePx - (box.clientWidth - tileWidthPx) / 2);
    box.scrollTo({ behavior, left: targetLeft });
  }, [selected, selectedVisible, selectedIndex, scrollKey, stridePx, tileWidthPx]);

  // 鼠标竖向滚轮也能横滚胶片条；触控板横向手势照常。
  useEffect(() => {
    const box = container.current;
    if (!box || !ready) return;
    const onWheel = (event: WheelEvent) => {
      if (Math.abs(event.deltaY) <= Math.abs(event.deltaX) || box.scrollWidth <= box.clientWidth) return;
      const delta = event.deltaMode === WheelEvent.DOM_DELTA_LINE ? event.deltaY * 16 : event.deltaY;
      const room = delta > 0 ? box.scrollWidth - box.clientWidth - box.scrollLeft : box.scrollLeft;
      if (room <= 0) return;
      event.preventDefault();
      box.scrollLeft += delta;
    };
    box.addEventListener("wheel", onWheel, { passive: false });
    return () => box.removeEventListener("wheel", onWheel);
  }, [ready]);

  const handleScroll = useCallback(() => {
    const box = container.current;
    if (!box) return;
    savedScrollLeftRef.current = box.scrollLeft;
    if (!windowed) return;
    const nextIndex = Math.floor(box.scrollLeft / Math.max(1, strideRef.current));
    setScrollAnchorIndex((prev) => (prev === nextIndex ? prev : nextIndex));
  }, [windowed, savedScrollLeftRef]);

  const currentHref = buildStudioPath(location);
  const pendingShotHref = useStudioStore((s) => s.pendingShotHref);
  // Capture currentHref in closure so ref attachment on an already-mounted filmstrip
  // sees the committed destination before parent layout effects update refs.
  const revealShot = useCallback(
    (button: HTMLButtonElement | null) => {
      const store = useStudioStore.getState();
      if (!button || store.pendingShotHref !== currentHref) return;
      // 返回时脚本可能仍在加载。新目标就绪后，旧位置不能再覆盖此次定位。
      store.consumePendingScroll(scrollKey);
      store.setPendingShotHref(null);
      button.scrollIntoView({ block: "nearest", inline: "nearest" });
      if (windowed && selectedIndex >= 0) {
        const nextAnchor = Math.max(0, selectedIndex - 2);
        setScrollAnchorIndex((prev) => (prev === nextAnchor ? prev : nextAnchor));
      }
    },
    [currentHref, scrollKey, selectedIndex, windowed],
  );

  const handleSelect = useCallback((id: string) => {
    goRef.current({ ...locationRef.current, selection: { kind: "shot", shot_id: id } });
  }, []);

  const handleMove = useCallback((next: SortableMove<string>) => {
    void moveRef.current(next);
  }, []);

  const draggingIndex = useMemo(
    () => (draggingId ? visible.findIndex((shot) => shot.id === draggingId) : -1),
    [visible, draggingId],
  );

  const visibleCount = Math.max(1, Math.ceil(viewportWidth / Math.max(1, stridePx)));
  let startIdx = 0;
  let endIdx = visible.length;
  if (windowed) {
    const clampedAnchor = Math.min(scrollAnchorIndex, Math.max(0, visible.length - 1));
    startIdx = Math.max(0, clampedAnchor - FILMSTRIP_OVERSCAN);
    endIdx = Math.min(visible.length, clampedAnchor + visibleCount + FILMSTRIP_OVERSCAN);
    if (pendingShotHref && selectedIndex >= 0 && (selectedIndex < startIdx || selectedIndex >= endIdx)) {
      startIdx = Math.max(0, selectedIndex - FILMSTRIP_OVERSCAN);
      endIdx = Math.min(visible.length, selectedIndex + visibleCount + FILMSTRIP_OVERSCAN);
    }
    if (draggingIndex >= 0) {
      startIdx = Math.min(startIdx, draggingIndex);
      endIdx = Math.max(endIdx, draggingIndex + 1);
    }
  }

  const windowedShots = windowed ? visible.slice(startIdx, endIdx) : visible;
  const leftPadPx = windowed ? startIdx * stridePx : 0;
  const rightPadPx = windowed ? Math.max(0, (visible.length - endIdx) * stridePx) : 0;

  return (
    <section aria-label={t("shots_strip")} data-testid="shot-strip" className="glass-surface mx-2.5 mb-2.5 flex min-w-0 shrink-0 items-center gap-1 rounded-2xl px-2">
      <ShotFilterControls read={read} density={density} />
      <div
        ref={scrollRef}
        data-testid="shot-strip-scroll"
        style={vars}
        onScroll={handleScroll}
        className="relative min-w-0 flex-1 overflow-x-auto overflow-y-hidden p-2 max-md:pr-5 max-md:[mask-image:linear-gradient(to_left,transparent,black_14px)]"
      >
        {!visible.length ? (
          <p className="text-xs text-muted-foreground">{t("shots_no_results")}</p>
        ) : (
          <SortableList
            ids={visibleIds}
            orientation="horizontal"
            disabled={sortDisabled}
            getName={identityId}
            onMove={handleMove}
            onActiveChange={setDraggingId}
          >
            <ul
              className="flex w-max gap-2"
              style={windowed ? { paddingLeft: leftPadPx, paddingRight: rightPadPx } : undefined}
            >
              {windowedShots.map((shot) => {
                const isSelected = shot.id === selected;
                const thumbUrl = shot.thumbnail
                  ? API.getFileUrl(location.project, shot.thumbnail, fingerprint(shot.thumbnail), { width: 320 })
                  : null;
                return (
                  <FilmstripTile
                    key={shot.id}
                    shot={shot}
                    thumbUrl={thumbUrl}
                    selected={isSelected}
                    marker={agentMarkers.get(shot.id)}
                    sortDisabled={sortDisabled}
                    reorderLabel={t("shots_reorder", { id: shot.id })}
                    onSelect={handleSelect}
                    revealRef={pendingShotHref && isSelected ? revealShot : undefined}
                  />
                );
              })}
            </ul>
          </SortableList>
        )}
      </div>
      <InsertShot read={read} />
      <Button
        size="sm"
        variant="ghost"
        className="max-sm:size-10 max-sm:px-0"
        aria-label={t("shots_grid_open")}
        title={t("shots_grid_shortcut")}
        aria-keyshortcuts="G Alt+G"
        onClick={() => update({ grid: true })}
      >
        <LayoutGrid className="max-sm:size-5" /><span className="max-sm:hidden">{t("shots_grid_open")}</span>
      </Button>
    </section>
  );
}
