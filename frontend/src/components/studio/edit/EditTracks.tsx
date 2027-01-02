import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type HTMLAttributes, type KeyboardEvent, type PointerEvent, type ReactNode, type RefObject } from "react";
import { GripVertical } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useProjectsStore } from "@/stores/projects-store";
import { API } from "@/api";
import { cn } from "cn";
import { TimelineToolbar, ZOOMS } from "./TimelineToolbar";
import { CutTransition, CutTransitionPopover, TrackClipVideo, TRIM_TOP, useThumbnails } from "./TrackClipVideo";
import { TrackClipAudio } from "./TrackClipAudio";
import type { AudioClip, EDIT_TRANSITIONS, EditClip, EditTimelinePreviewMedia, TimelineOperation } from "@/types/edit-timeline";
import { MIN_PICTURE, canSplit, roundMs, splitOperations } from "./edit-operations";
import { useEditSession, type EditView } from "./edit-session";
import { clipLabel, formatSeconds, rulerStep, timecode, unitHue } from "./timeline-format";
import type { PreviewPlayer } from "./usePreviewPlayer";

/**
 * 受控四轨：视频、旁白、字幕、音乐。拖动只在本地试排（改动宽度与位置的显示），
 * 松手时把整个手势作为一批操作提交一次；Esc 或指针被系统取消时放弃，不落稿。
 */
const FIT_PADDING_SECONDS = 1;
// 横向视窗分桶与预渲染缓冲：无布局宽度（如 jsdom）时回退到典型桌面视口宽。
const FALLBACK_VIEWPORT_WIDTH = 1200;
const MIN_OVERSCAN_PX = 240;
const OVERSCAN_RATIO = 0.35;

/** 让整条时间线（另留 1 秒）放进轨道内容区可见宽度的最大缩放档；宽度未知时取中档。 */
function fitZoom(width: number, duration: number): number {
  if (width <= 0) return 2;
  let fits = 0;
  ZOOMS.forEach((pps, index) => {
    if ((duration + FIT_PADDING_SECONDS) * pps <= width) fits = index;
  });
  return fits;
}
// 宽度只决定能否摆下两个手柄。短片段可用键盘选择或放大编辑，不挤动后续切点。
const HANDLE_THRESHOLD = 16;
// 片段间距和边框占 4px。触摸手柄各占 24px，不让相邻操作重叠。
const TOUCH_MOVE_WIDTH = 24 + 4;
const TOUCH_TRIM_WIDTH = 3 * 24 + 4;
function blockWidth(width: number) {
  return width < HANDLE_THRESHOLD ? Math.max(width, 2) : width - 2;
}
function pixelsPerSecond(zoom: number) {
  return ZOOMS[0] * 2 ** zoom;
}

const CLICK_SLOP = 4;
const minAudio = (item: AudioClip) => item.role === "music" ? 0.1 : 0.05;

type GestureKind = "move" | "trim-in" | "trim-out" | "audio-move" | "audio-in" | "audio-out";
interface Gesture {
  view: EditView;
  zoom: number;
  kind: GestureKind;
  id: string;
  originX: number;
  dx: number;
  dragging: boolean;
  pointer: number;
}

function clamp(value: number, min: number, max: number) {
  return Math.min(Math.max(value, min), max);
}

/** 片段截取在手势 dx 下的新入出点；超出素材或短于最短画面时夹住。 */
function trimmed(clip: EditClip, kind: GestureKind, delta: number) {
  const trim = clip.trim;
  if (!trim) return null;
  const limit = clip.media_type === "image" ? 60 : clip.source_duration ?? trim.source_out;
  if (limit < MIN_PICTURE) return null;
  // 换短版后旧入点也可能已越界。只有作者拖动手柄时才重设这段区间。
  const start = Math.round((limit - trim.source_in) * 1e6) >= MIN_PICTURE * 1e6 ? trim.source_in : 0;
  const end = clamp(trim.source_out, MIN_PICTURE, limit);
  if (kind === "trim-in") {
    return { source_in: clamp(roundMs(start + delta), 0, end - MIN_PICTURE), source_out: end };
  }
  return { source_in: start, source_out: clamp(roundMs(trim.source_out + delta), start + MIN_PICTURE, limit) };
}

function audioMoved(item: AudioClip, kind: GestureKind, delta: number, duration: number) {
  if (kind === "audio-move") {
    const start = clamp(roundMs(item.start + delta), 0, Math.max(duration - 0.001, 0));
    return start === item.start ? null : { start };
  }
  const limit = item.source_duration;
  if (limit === null || limit <= minAudio(item)) return null;
  if (kind === "audio-in") {
    const sourceIn = clamp(roundMs(item.source_in + delta), Math.max(0, item.source_in - item.start), item.source_out - minAudio(item));
    if (sourceIn === item.source_in) return null;
    return { start: Math.max(0, item.start + (sourceIn - item.source_in)), source_in: sourceIn };
  }
  const sourceOut = clamp(roundMs(item.source_out + delta), item.source_in + minAudio(item), limit);
  return sourceOut === item.source_out ? null : { source_out: sourceOut };
}

function moveDestination(gesture: Gesture) {
  const { readout } = gesture.view;
  const pps = pixelsPerSecond(gesture.zoom);
  if (gesture.kind !== "move") return null;
  const others = readout.clips.filter((clip) => clip.id !== gesture.id);
  const dragged = readout.clips.find((clip) => clip.id === gesture.id);
  if (!dragged) return null;
  const center = (dragged.start + dragged.duration / 2) * pps + gesture.dx;
  const gap = others.filter((clip) => (clip.start + clip.duration / 2) * pps < center).length;
  return { after: gap === 0 ? null : others[gap - 1].id, x: gap === 0 ? 0 : (others[gap - 1].start + others[gap - 1].duration) * pps };
}

type TrimDomState = {
  dragged: { el: HTMLElement; baseWidth: string } | null;
  shifted: HTMLElement[];
  canvasExpanded: boolean;
};

function clearTrimDomState(state: TrimDomState, originNode: HTMLElement | null) {
  if (state.dragged) {
    state.dragged.el.style.width = state.dragged.baseWidth;
    state.dragged = null;
  }
  if (state.shifted.length) {
    for (const el of state.shifted) el.style.transform = "";
    state.shifted = [];
  }
  if (state.canvasExpanded && originNode) {
    originNode.style.width = "";
    state.canvasExpanded = false;
  }
}

function applyTrimDomState(
  state: TrimDomState,
  lane: HTMLElement,
  originNode: HTMLElement | null,
  active: Gesture,
  manualZoom: number | null,
) {
  if (!active.dragging || (active.kind !== "trim-in" && active.kind !== "trim-out")) return;
  const { readout: activeReadout } = active.view;
  const activePps = pixelsPerSecond(active.zoom);
  const index = activeReadout.clips.findIndex((clip) => clip.id === active.id);
  if (index < 0) return;
  const clip = activeReadout.clips[index];
  const preview = trimmed(clip, active.kind, active.dx / activePps);
  if (!preview || !clip.trim) return;
  const shift = preview.source_out - preview.source_in - (clip.trim.source_out - clip.trim.source_in);
  const shiftPx = shift * activePps;
  const newWidth = (preview.source_out - preview.source_in + clip.hold) * activePps;
  const baseWidth = `${blockWidth(clip.duration * activePps)}px`;

  const prevDragged = state.dragged;
  const prevShifted = state.shifted;
  const buttons = lane.querySelectorAll<HTMLButtonElement>("button[data-clip-index]");
  const nextShifted: HTMLElement[] = [];
  const nextShiftedSet = new Set<HTMLElement>();
  let nextDragged: { el: HTMLElement; baseWidth: string } | null = null;
  for (const button of buttons) {
    const buttonIndex = Number(button.dataset.clipIndex);
    if (buttonIndex === index) {
      button.style.width = `${blockWidth(newWidth)}px`;
      nextDragged = { el: button, baseWidth };
    } else if (buttonIndex > index) {
      button.style.transform = shiftPx ? `translate3d(${shiftPx}px, 0, 0)` : "";
      nextShifted.push(button);
      nextShiftedSet.add(button);
    }
  }
  if (prevDragged && prevDragged.el !== nextDragged?.el) {
    prevDragged.el.style.width = prevDragged.baseWidth;
  }
  for (const el of prevShifted) {
    if (!nextShiftedSet.has(el)) el.style.transform = "";
  }
  state.dragged = nextDragged;
  state.shifted = nextShifted;

  if (originNode) {
    const baseSeconds = manualZoom === null
      ? activeReadout.duration + FIT_PADDING_SECONDS
      : Math.max(activeReadout.duration + 4, 10);
    const expandedEnd = activeReadout.duration + Math.max(shift, 0);
    const expandedSeconds = manualZoom === null
      ? expandedEnd + FIT_PADDING_SECONDS
      : Math.max(expandedEnd + 4, 10);
    if (expandedSeconds > baseSeconds) {
      originNode.style.width = `${expandedSeconds * activePps}px`;
      state.canvasExpanded = true;
    } else if (state.canvasExpanded) {
      originNode.style.width = "";
      state.canvasExpanded = false;
    }
  }
}

/** 播放头指针：订阅 player.subscribeTime 并直接写入 GPU 合成属性 translate3d，60fps 零 React 重渲染。 */
const PlayheadOverlay = memo(function PlayheadOverlay({ player, pps }: { player: PreviewPlayer; pps: number }) {
  const ref = useRef<HTMLSpanElement>(null);
  const { getTime, subscribeTime } = player;
  useLayoutEffect(() => {
    const node = ref.current;
    if (!node) return;
    const sync = (at: number) => {
      node.style.transform = `translate3d(${at * pps}px, 0, 0)`;
    };
    sync(getTime());
    return subscribeTime(sync);
  }, [getTime, pps, subscribeTime]);

  return (
    <span
      ref={ref}
      aria-hidden
      data-testid="edit-playhead"
      className="pointer-events-none absolute inset-y-0 left-0 w-0.5 bg-primary will-change-transform"
    >
      <span data-knob className="pointer-events-auto touch-none max-md:before:absolute max-md:before:-inset-2 absolute top-3.5 left-1/2 h-3.5 w-3 -translate-x-1/2 cursor-ew-resize rounded-t-xs rounded-b-full bg-primary shadow-sm" />
    </span>
  );
});

export const EditTracks = memo(function EditTracks({ view, player }: {
  view: EditView; player: PreviewPlayer;
}) {
  const thumbs = useThumbnails();
  const fingerprints = useProjectsStore((s) => s.assetFingerprints);
  const [snap, setSnap] = useState(true);
  const { t } = useTranslation("dashboard");
  const session = useEditSession();
  // 首次挂载时按轨道区宽度自适应；作者手动缩放后以手动档为准。
  const [manualZoom, setManualZoom] = useState<number | null>(null);
  const manualZoomRef = useRef<number | null>(null);
  const [trackWidth, setTrackWidth] = useState(0);
  const trackWidthRef = useRef(0);
  // 内容区与标签列同源：可见宽度取滚动容器宽度减去内容区实际偏移（标签列随根字号变化）。
  const origin = useRef<HTMLDivElement | null>(null);
  const videoLaneRef = useRef<HTMLDivElement | null>(null);
  const scrollLeftRef = useRef(0);
  const [scrollWindowLeft, setScrollWindowLeft] = useState(0);
  const pendingZoomScrollRef = useRef<{ pps: number; scrollLeft: number; write: boolean } | null>(null);
  const syncScrollWindow = useCallback((left: number) => {
    const clamped = Math.max(0, left);
    scrollLeftRef.current = clamped;
    const width = trackWidthRef.current > 0 ? trackWidthRef.current : FALLBACK_VIEWPORT_WIDTH;
    const overscan = Math.max(MIN_OVERSCAN_PX, Math.round(width * OVERSCAN_RATIO));
    const bucket = Math.max(120, Math.floor(overscan / 2));
    const quantized = Math.floor(clamped / bucket) * bucket;
    setScrollWindowLeft((prev) => (prev === quantized ? prev : quantized));
  }, []);
  const measure = useCallback((node: HTMLDivElement | null) => {
    origin.current = node;
    const scroller = node?.closest<HTMLElement>('[data-testid="edit-tracks"]');
    if (!node || !scroller) return;
    const update = () => {
      const nextWidth = Math.max(0, scroller.clientWidth - node.offsetLeft);
      trackWidthRef.current = nextWidth;
      setTrackWidth((prev) => (prev === nextWidth ? prev : nextWidth));
      syncScrollWindow(scroller.scrollLeft);
    };
    update();
    const observer = new ResizeObserver(update);
    observer.observe(scroller);
    return () => observer.disconnect();
  }, [syncScrollWindow]);
  const [gesture, setGesture] = useState<Gesture | null>(null);
  const gestureRef = useRef<Gesture | null>(null);
  const trimThresholdRef = useRef<{ trimmable: boolean; touchTrim: boolean } | null>(null);
  const trimDomRef = useRef<TrimDomState>({ dragged: null, shifted: [], canvasExpanded: false });
  const [openCut, setOpenCut] = useState<{ clipId: string; anchor: HTMLButtonElement } | null>(null);
  const scrub = useRef<{ pointer: number; offset: number } | null>(null);
  const pagingSuppressedRef = useRef(false);
  // 试排和松手都按手势开始时的顺序、区间和像素比例计算。SSE 重读仍在后台进行。
  const { readout, media } = gesture?.view ?? view;
  // 检查器有未保存输入时只换选中项（先询问保存或放弃），不开始拖动或快捷键编辑。
  const editable = !session.readOnly && !session.saving && !session.draft && !session.subtitleInput && !session.numericInput;
  const duration = readout.duration;
  const zoom = gesture?.zoom ?? manualZoom ?? fitZoom(trackWidth, duration);
  const pps = pixelsPerSecond(zoom);
  const selected = session.selection;
  const scroller = useRef<HTMLDivElement>(null);
  const previousScale = useRef(pps);
  const { getTime, subscribeTime, playing } = player;

  // Keep the same time under the playhead while zooming without forcing synchronous layout reads.
  useLayoutEffect(() => {
    const node = scroller.current;
    if (!node || previousScale.current === pps) return;
    const prevPps = previousScale.current;
    previousScale.current = pps;
    const pending = pendingZoomScrollRef.current;
    pendingZoomScrollRef.current = null;
    if (pending && pending.pps === pps) {
      if (pending.write) node.scrollLeft = pending.scrollLeft;
      return;
    }
    const at = getTime();
    const delta = at * pps - at * prevPps;
    if (delta === 0) return;
    const nextLeft = Math.max(0, scrollLeftRef.current + delta);
    scrollLeftRef.current = nextLeft;
    node.scrollLeft = nextLeft;
  }, [getTime, pps]);

  // Page ahead during playback without triggering React re-renders.
  useEffect(() => {
    if (!playing) return;
    const pageAhead = (at: number) => {
      const node = scroller.current;
      if (!node || gestureRef.current || scrub.current || pagingSuppressedRef.current) return;
      const x = at * pps;
      const visible = trackWidthRef.current || (node.clientWidth - (origin.current?.offsetLeft ?? 0));
      if (x < node.scrollLeft || x > node.scrollLeft + visible - 10) {
        const nextLeft = Math.max(0, x - visible / 4);
        node.scrollLeft = nextLeft;
        syncScrollWindow(nextLeft);
      }
    };
    pageAhead(getTime());
    return subscribeTime(pageAhead);
  }, [getTime, playing, pps, subscribeTime, syncScrollWindow]);

  const schedule = useMemo(() => new Map(media.schedule.clips.map((clip) => [clip.clip_id, clip])), [media]);
  const sounds = useMemo(() => new Map(media.schedule.audio_clips.map((clip) => [clip.clip_id, clip])), [media]);
  const audioLanes = useMemo(() => {
    const count = Math.max(0, ...readout.audio_clips.map((item) => item.lane)) + 1;
    const buckets: AudioClip[][] = Array.from({ length: count }, () => []);
    for (const item of readout.audio_clips) buckets[item.lane]?.push(item);
    return buckets;
  }, [readout.audio_clips]);

  // 拖动中的本地试排：仅用于手势起手/手柄阈值跨越时同步 React 状态；日常拖动直接走 DOM/GPU。
  const isTrimGesture = gesture?.dragging && (gesture.kind === "trim-in" || gesture.kind === "trim-out");
  const draggedIndex = isTrimGesture
    ? readout.clips.findIndex((clip) => clip.id === gesture.id)
    : -1;
  const draggedClip = draggedIndex >= 0 ? readout.clips[draggedIndex] : null;
  const trimPreview = draggedClip && gesture ? trimmed(draggedClip, gesture.kind, gesture.dx / pps) : null;
  // 自适应画布与选档共用尾部留白，手动缩放保留原有的拖动空间；修剪期间冻结 --tracks-w 避免祖先自定义属性失效风暴。
  const baseCanvasSeconds = manualZoom === null ? duration + FIT_PADDING_SECONDS : Math.max(duration + 4, 10);
  const totalWidth = baseCanvasSeconds * pps;

  // 横向视窗裁剪窗口（像素 -> 秒），并对缩短/缩小时的右边界进行夹紧避免视窗悬空。
  const viewportWidth = trackWidth > 0 ? trackWidth : FALLBACK_VIEWPORT_WIDTH;
  const overscanPx = Math.max(MIN_OVERSCAN_PX, Math.round(viewportWidth * OVERSCAN_RATIO));
  const maxScrollLeft = Math.max(0, totalWidth - viewportWidth);
  const effectiveScrollLeft = Math.min(scrollWindowLeft, maxScrollLeft);
  const winStartSec = Math.max(0, effectiveScrollLeft - overscanPx) / pps;
  const winEndSec = (effectiveScrollLeft + viewportWidth + overscanPx) / pps;

  const selectedClipId = selected?.kind === "clip" ? selected.id : selected?.kind === "subtitle" ? selected.clipId : null;
  const gestureClipId = gesture && !gesture.kind.startsWith("audio") ? gesture.id : null;
  const openCutId = openCut?.clipId ?? null;

  const visibleClips = useMemo(() => {
    const clips = readout.clips;
    const pinnedIndices = new Set<number>();
    if (selectedClipId || gestureClipId || openCutId) {
      for (let i = 0; i < clips.length; i++) {
        const id = clips[i].id;
        if (id === selectedClipId || id === gestureClipId || id === openCutId) {
          pinnedIndices.add(i);
          if (i > 0) pinnedIndices.add(i - 1);
          if (i + 1 < clips.length) pinnedIndices.add(i + 1);
        }
      }
    }
    const items: Array<{ clip: EditClip; index: number }> = [];
    for (let i = 0; i < clips.length; i++) {
      const clip = clips[i];
      if ((clip.start + clip.duration >= winStartSec && clip.start <= winEndSec) || pinnedIndices.has(i)) {
        items.push({ clip, index: i });
      }
    }
    return items;
  }, [gestureClipId, openCutId, readout.clips, selectedClipId, winEndSec, winStartSec]);

  const visibleNarrations = useMemo(() => {
    const list = media.schedule.narrations;
    const out: typeof list = [];
    for (const item of list) {
      const startSec = item.start_us / 1e6;
      const endSec = startSec + item.duration_us / 1e6;
      if ((endSec >= winStartSec && startSec <= winEndSec) || (selected?.kind === "clip" && item.clip_id === selected.id)) {
        out.push(item);
      }
    }
    return out;
  }, [media.schedule.narrations, selected, winEndSec, winStartSec]);

  const visibleSubtitles = useMemo(() => {
    const list = media.schedule.subtitles;
    const out: typeof list = [];
    for (const item of list) {
      const startSec = item.start_us / 1e6;
      const endSec = startSec + item.duration_us / 1e6;
      if (
        (endSec >= winStartSec && startSec <= winEndSec) ||
        (selected?.kind === "subtitle" && item.clip_id === selected.clipId && item.sentence === selected.index)
      ) {
        out.push(item);
      }
    }
    return out;
  }, [media.schedule.subtitles, selected, winEndSec, winStartSec]);

  const selectedAudioId = selected?.kind === "audio" ? selected.id : null;
  const gestureAudioId = gesture && gesture.kind.startsWith("audio") ? gesture.id : null;
  const visibleAudioLanes = useMemo(
    () =>
      audioLanes.map((laneItems) =>
        laneItems.filter(
          (item) =>
            (item.end >= winStartSec && item.start <= winEndSec) ||
            item.id === selectedAudioId ||
            item.id === gestureAudioId,
        ),
      ),
    [audioLanes, gestureAudioId, selectedAudioId, winEndSec, winStartSec],
  );

  const moveTarget = gesture?.dragging && Math.abs(gesture.dx) >= CLICK_SLOP && moveDestination(gesture);

  const clearTrimDom = useCallback(() => {
    clearTrimDomState(trimDomRef.current, origin.current);
  }, []);

  const applyTrimDom = useCallback((active: Gesture) => {
    const lane = videoLaneRef.current;
    if (!lane) return;
    applyTrimDomState(trimDomRef.current, lane, origin.current, active, manualZoomRef.current);
  }, []);

  // Re-apply trim DOM preview if React re-renders mid-drag (e.g. handle threshold crossing or scroll window update),
  // and guarantee clean restoration when trim ends.
  useLayoutEffect(() => {
    const active = gestureRef.current;
    if (active?.dragging && (active.kind === "trim-in" || active.kind === "trim-out")) {
      applyTrimDom(active);
      return;
    }
    clearTrimDom();
  }, [applyTrimDom, clearTrimDom, gesture, pps, visibleClips]);

  const finish = useCallback(async (done: Gesture) => {
    const { readout: doneReadout } = done.view;
    const delta = done.dx / pixelsPerSecond(done.zoom);
    const target = moveDestination(done);
    let summary = "";
    let operations: TimelineOperation[] = [];
    if (done.kind === "move" && target) {
      const index = doneReadout.clips.findIndex((clip) => clip.id === done.id);
      const before = index > 0 ? doneReadout.clips[index - 1].id : null;
      if (target.after !== before) {
        operations = [{ op: "move", clip: done.id, after: target.after }];
        summary = t("edit_summary_move", { clip: clipLabel(doneReadout.clips[index], index) });
      }
    } else if (done.kind === "trim-in" || done.kind === "trim-out") {
      const clip = doneReadout.clips.find((item) => item.id === done.id);
      const trim = clip && trimmed(clip, done.kind, delta);
      if (clip?.trim && trim && (trim.source_in !== clip.trim.source_in || trim.source_out !== clip.trim.source_out)) {
        operations = [{ op: "set_trim", clip: clip.id, trim }];
        summary = t("edit_summary_trim", { clip: clipLabel(clip), in: formatSeconds(trim.source_in), out: formatSeconds(trim.source_out) });
      }
    } else {
      const item = doneReadout.audio_clips.find((sound) => sound.id === done.id);
      const patch = item && audioMoved(item, done.kind, delta, doneReadout.duration);
      if (item && patch) {
        operations = [{ op: "update_audio", clip: item.id, start: patch.start,
          trim: patch.source_in !== undefined || patch.source_out !== undefined
            ? { source_in: patch.source_in ?? item.source_in, source_out: patch.source_out ?? item.source_out } : undefined }];
        summary = t("edit_summary_audio", { clip: item.name || t("edit_audio") });
      }
    }
    if (operations.length) await session.commit(summary, operations, doneReadout);
  }, [session, t]);

  const activate = useCallback((clip: EditClip, scroll = false) => {
    session.select({ kind: "clip", id: clip.id }, () => {
      player.seek(clip.start, "clip");
      if (scroll && scroller.current) {
        const nextLeft = Math.max(0, clip.start * pps - 24);
        scroller.current.scrollLeft = nextLeft;
        syncScrollWindow(nextLeft);
      }
    });
  }, [player, pps, session, syncScrollWindow]);

  const interaction = { view, readout, zoom, pps, duration, snap, editable, session, player, finish, activate };
  const interactionRef = useRef(interaction);
  useLayoutEffect(() => {
    interactionRef.current = interaction;
    manualZoomRef.current = manualZoom;
  });

  const onSetZoom = useCallback((nextZoom: number) => {
    const current = interactionRef.current;
    const nextPps = pixelsPerSecond(nextZoom);
    const at = current.player.getTime();
    const delta = at * nextPps - at * current.pps;
    // Read scrollLeft before React mutates DOM styles so zoom never triggers forced synchronous layout reads.
    const currentLeft = scroller.current?.scrollLeft ?? scrollLeftRef.current;
    const visibleWidth = trackWidthRef.current > 0 ? trackWidthRef.current : FALLBACK_VIEWPORT_WIDTH;
    const nextTotalWidth = Math.max(current.duration + 4, 10) * nextPps;
    const maxNextLeft = Math.max(0, nextTotalWidth - visibleWidth);
    const nextLeft = clamp(currentLeft + delta, 0, maxNextLeft);
    pendingZoomScrollRef.current = { pps: nextPps, scrollLeft: nextLeft, write: nextLeft !== currentLeft };
    syncScrollWindow(nextLeft);
    setManualZoom(nextZoom);
  }, [syncScrollWindow]);

  const onActivateClip = useCallback((clip: EditClip) => {
    interactionRef.current.activate(clip);
  }, []);

  const onSelectClip = useCallback((clipId: string) => {
    interactionRef.current.session.select({ kind: "clip", id: clipId });
  }, []);

  const onSelectSubtitle = useCallback((clipId: string, index: number, source: string) => {
    interactionRef.current.session.select({ kind: "subtitle", clipId, index, source });
  }, []);

  const onSelectAudio = useCallback((id: string) => {
    interactionRef.current.session.select({ kind: "audio", id });
  }, []);

  const onToggleCut = useCallback((clipId: string, anchor: HTMLButtonElement) => {
    setOpenCut((prev) => (prev?.clipId === clipId ? null : { clipId, anchor }));
  }, []);

  const onCloseCut = useCallback(() => {
    setOpenCut(null);
  }, []);

  const onCommitTransition = useCallback((clip: EditClip, type: (typeof EDIT_TRANSITIONS)[number] | null) => {
    const current = interactionRef.current;
    void current.session.commit(t("edit_summary_transition", { clip: clipLabel(clip) }), [{
      op: "set_transition",
      clip: clip.id,
      transition: type ? { type, duration: clip.transition_to_next?.duration ?? 0.5 } : null,
    }]);
  }, [t]);

  const onBeginGesture = useCallback((kind: GestureKind, id: string, event: PointerEvent<HTMLElement>) => {
    if (event.button !== 0 || gestureRef.current || scrub.current) return;
    event.stopPropagation();
    const current = interactionRef.current;
    // 试排缩到阈值以下时手柄会卸载。由始终在场的片段按钮接收松手、取消和后续按键。
    const block = current.editable ? event.currentTarget.closest("button") : null;
    if (block) pagingSuppressedRef.current = true;
    try {
      if (kind === "move") {
        const clip = current.readout.clips.find((item) => item.id === id);
        if (clip) current.activate(clip);
      }
      if (kind.startsWith("audio")) current.session.select({ kind: "audio", id });
      if (!block) return;
      block.focus({ preventScroll: true });
      block.setPointerCapture(event.pointerId);
      setOpenCut((prev) => (prev ? null : prev));
      gestureRef.current = {
        view: current.view,
        zoom: current.zoom,
        kind,
        id,
        originX: event.clientX,
        dx: 0,
        dragging: false,
        pointer: event.pointerId,
      };
    } finally {
      pagingSuppressedRef.current = false;
    }
  }, []);

  const onMove = useCallback((event: PointerEvent<HTMLElement>) => {
    const current = gestureRef.current;
    if (!current || current.pointer !== event.pointerId) return;
    const ctx = interactionRef.current;
    let dx = event.clientX - current.originX;
    const reachedSlop = Math.abs(dx) >= CLICK_SLOP;
    const startingDrag = reachedSlop && !current.dragging;
    if (startingDrag) ctx.session.setTrial(true);
    if (ctx.snap && !event.altKey && (reachedSlop || current.dragging) && current.kind !== "move") {
      const activeReadout = current.view.readout;
      const activePps = pixelsPerSecond(current.zoom);
      const clip = activeReadout.clips.find((item) => item.id === current.id);
      const item = activeReadout.audio_clips.find((sound) => sound.id === current.id);
      const edge = clip ? clip.start + (current.kind === "trim-out" ? clip.duration - clip.hold : 0)
        : current.kind === "audio-out" ? item?.end : item?.start;
      if (edge !== undefined) {
        let closest = (ctx.player.getTime() - edge) * activePps;
        let bestDist = Math.abs(closest - dx);
        const endCandidate = (activeReadout.duration - edge) * activePps;
        const endDist = Math.abs(endCandidate - dx);
        if (endDist < bestDist) {
          closest = endCandidate;
          bestDist = endDist;
        }
        for (const c of activeReadout.clips) {
          const candidate = (c.start - edge) * activePps;
          const dist = Math.abs(candidate - dx);
          if (dist < bestDist) {
            closest = candidate;
            bestDist = dist;
          }
        }
        if (bestDist < 5) dx = closest;
      }
    }
    const next: Gesture = { ...current, dx, dragging: current.dragging || reachedSlop };
    gestureRef.current = next;
    if (!next.dragging) return;

    if (next.kind === "trim-in" || next.kind === "trim-out") {
      const activePps = pixelsPerSecond(next.zoom);
      const clip = next.view.readout.clips.find((item) => item.id === next.id);
      const preview = clip ? trimmed(clip, next.kind, next.dx / activePps) : null;
      const nextWidth = clip && preview ? (preview.source_out - preview.source_in + clip.hold) * activePps : clip ? clip.duration * activePps : 0;
      const nextThresholds = {
        trimmable: nextWidth >= HANDLE_THRESHOLD,
        touchTrim: nextWidth >= TOUCH_TRIM_WIDTH,
      };
      const prevThresholds = trimThresholdRef.current;
      const thresholdChanged = !prevThresholds ||
        prevThresholds.trimmable !== nextThresholds.trimmable ||
        prevThresholds.touchTrim !== nextThresholds.touchTrim;
      if (startingDrag || thresholdChanged) {
        trimThresholdRef.current = nextThresholds;
        setGesture(next);
      }
      applyTrimDom(next);
      return;
    }

    setGesture(next);
  }, [applyTrimDom]);

  const onUp = useCallback((event: PointerEvent<HTMLElement>) => {
    const current = gestureRef.current;
    if (!current || current.pointer !== event.pointerId) return;
    gestureRef.current = null;
    trimThresholdRef.current = null;
    clearTrimDom();
    const ctx = interactionRef.current;
    if (current.dragging) {
      setGesture(null);
      ctx.session.setTrial(false);
    }
    if (Math.abs(current.dx) >= CLICK_SLOP) void ctx.finish(current);
  }, [clearTrimDom]);

  const cancel = useCallback((event?: PointerEvent<HTMLElement>) => {
    const current = gestureRef.current;
    if (!current) return;
    if (event && event.pointerId !== current.pointer) return;
    gestureRef.current = null;
    trimThresholdRef.current = null;
    clearTrimDom();
    if (current.dragging) {
      setGesture(null);
      interactionRef.current.session.setTrial(false);
    }
  }, [clearTrimDom]);

  const { setTrial } = session;
  useEffect(() => {
    const onWindowBlur = () => {
      if (gestureRef.current) cancel();
    };
    window.addEventListener("blur", onWindowBlur);
    return () => {
      window.removeEventListener("blur", onWindowBlur);
      gestureRef.current = null;
      trimThresholdRef.current = null;
      clearTrimDom();
      setTrial(false);
    };
  }, [cancel, clearTrimDom, setTrial]);
  const gestureHandlers = useMemo<Handlers>(
    () => ({ onPointerMove: onMove, onPointerUp: onUp, onPointerCancel: cancel, onLostPointerCapture: cancel }),
    [cancel, onMove, onUp],
  );

  const seekFrom = (event: PointerEvent<HTMLElement>) => {
    if (scrub.current?.pointer !== event.pointerId) return;
    player.seek((event.clientX - event.currentTarget.getBoundingClientRect().left - scrub.current.offset) / pps);
  };
  const startScrub = (event: PointerEvent<HTMLElement>) => {
    if (event.button !== 0 || gestureRef.current || scrub.current || !(event.target instanceof Element) || event.target.closest("button")) return;
    if (event.pointerType === "touch" && !event.target.closest(".edit-ruler, [data-knob]")) return;
    const canvas = event.currentTarget;
    const offset = event.target.closest("[data-knob]") ? event.clientX - canvas.getBoundingClientRect().left - player.getTime() * pps : 0;
    scrub.current = { pointer: event.pointerId, offset };
    canvas.setPointerCapture(event.pointerId);
    canvas.closest<HTMLElement>('[data-testid="edit-tracks"]')?.focus({ preventScroll: true });
    player.pause();
    seekFrom(event);
  };

  const selectedClip = selected?.kind === "clip" ? readout.clips.find((clip) => clip.id === selected.id) : undefined;
  const onSplit = useCallback(() => {
    const at = player.getTime();
    if (!editable || !selectedClip || !canSplit(selectedClip, at)) return;
    void session.commit(t("edit_summary_split", { clip: clipLabel(selectedClip) }), splitOperations(selectedClip, at));
  }, [editable, player, selectedClip, session, t]);

  const selectedAudio = selected?.kind === "audio" ? readout.audio_clips.find((item) => item.id === selected.id) : undefined;
  const remove = editable && selected && selected.kind !== "subtitle" &&
    (selectedClip || selectedAudio)
    ? () => void session.commit(t("edit_summary_delete", { clip: selectedClip ? clipLabel(selectedClip) : selectedAudio?.name || t("edit_audio") }), [
      { op: selected.kind === "clip" ? "delete" : "delete_audio", clip: selected.id },
    ]) : null;
  const onKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    if (event.defaultPrevented || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key === "Escape" && gestureRef.current) {
      cancel();
      event.preventDefault();
      return;
    }
    if (gestureRef.current || !editable || event.repeat || !selected || selected.kind === "subtitle") return;
    // 时间尺把焦点留在轨道上。Tab 只移动焦点，激活片段或音乐后才能对它执行快捷键。
    if (event.target !== event.currentTarget) {
      if (!(event.target instanceof HTMLButtonElement)) return;
      const id = selected.kind === "clip" ? event.target.dataset.clipId : event.target.dataset.audioId;
      if (id !== selected.id) return;
    }
    if (!event.shiftKey && (event.key === "Delete" || event.key === "Backspace")) {
      event.preventDefault();
      remove?.();
    } else if (event.key.toLowerCase() === "s" && selectedClip && canSplit(selectedClip, player.getTime())) {
      event.preventDefault();
      onSplit();
    }
  };

  const ticks = useMemo(() => {
    // 刻度至少相隔约 48 像素，标签不重叠：rulerStep 在 12 格内取最小的整齐间隔，仅渲染可见窗口。
    const step = rulerStep((48 / pps) * 12);
    const maxIndex = Math.floor(baseCanvasSeconds / step);
    const startIndex = Math.max(0, Math.floor(winStartSec / step));
    const endIndex = Math.min(maxIndex, Math.ceil(winEndSec / step));
    const out: number[] = [];
    for (let i = startIndex; i <= endIndex; i++) out.push(i * step);
    return out;
  }, [baseCanvasSeconds, pps, winEndSec, winStartSec]);

  const showCuts = !gesture || !gesture.dragging;
  const openCutIndex = openCut && editable && showCuts
    ? readout.clips.findIndex((clip) => clip.id === openCut.clipId)
    : -1;
  const openCutNext = openCutIndex >= 0 ? readout.clips[openCutIndex + 1] ?? null : null;
  const openCutCandidate = openCutIndex >= 0 && openCutNext ? readout.clips[openCutIndex] : null;
  const openCutWidth = openCutCandidate && openCutNext
    ? Math.min(24, Math.min(openCutCandidate.duration, openCutNext.duration) * pps - 2)
    : 0;
  const openCutClip = openCutCandidate && (openCutWidth >= 12 || openCutCandidate.transition_to_next)
    ? openCutCandidate
    : null;
  if (openCut && !openCutClip) setOpenCut(null);

  return (
    <section aria-label={t("edit_tracks_aria")} className="surface-island @container flex min-h-0 flex-col overflow-hidden pb-1 max-md:flex-[0_1_min(40%,320px)]">
      <TimelineToolbar
        zoom={zoom}
        setZoom={onSetZoom}
        snap={snap}
        toggleSnap={() => setSnap(!snap)}
        player={player}
        selectedClip={selectedClip}
        editable={editable}
        onSplit={onSplit}
        remove={remove}
        locate={(clip) => activate(clip, true)}
      />
      <div
        // oxlint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- 可滚动的轨道区需能用键盘聚焦
        tabIndex={0}
        role="group"
        aria-label={t("edit_tracks_keys")}
        onKeyDown={onKeyDown}
        onScroll={(event) => syncScrollWindow(event.currentTarget.scrollLeft)}
        ref={scroller}
        data-testid="edit-tracks"
        className="focus-ring relative min-h-0 flex-1 overflow-auto max-md:overscroll-contain"
      >
        {/* 标签列是外层左内边距；各轨内容与播放头共用内层原点，时间 t 落在 t × pps 处。 */}
        <div className="w-max min-w-full pl-24 max-md:pl-12">
        <div ref={measure} className="relative w-(--tracks-w) min-w-full" style={{ "--tracks-w": `${totalWidth}px` } as CSSProperties}
          onDragOver={(event) => {
            if (editable && event.dataTransfer.types.includes("application/x-arcreel-shot")) event.preventDefault();
          }}
          onDrop={(event) => {
            const unit = event.dataTransfer.getData("application/x-arcreel-shot");
            if (!editable || !thumbs.has(unit)) return;
            event.preventDefault();
            const at = (event.clientX - event.currentTarget.getBoundingClientRect().left) / pps;
            const after = [...readout.clips].reverse().find((clip) => clip.start + clip.duration / 2 <= at)?.id ?? null;
            void session.commit(t("edit_summary_insert", { unit }), [{ op: "insert", unit_id: unit, after }]);
          }}
          onPointerDown={startScrub} onPointerMove={seekFrom} onLostPointerCapture={(event) => {
            if (scrub.current?.pointer === event.pointerId) scrub.current = null;
          }}>
          <Lane className="h-7 max-md:h-10">
            <div data-testid="edit-ruler" title={t("edit_track_ruler")} className="edit-ruler absolute inset-0 touch-none cursor-col-resize overflow-hidden select-none">
              {ticks.map((tick) => (
                <span key={tick} className="num absolute top-0.5 text-[11px] leading-none text-muted-foreground" style={{ left: `${tick * pps + (tick === 0 ? 4 : 2)}px` }}>
                  {formatSeconds(tick)}s
                </span>
              ))}
            </div>
          </Lane>
          <Lane label={t("edit_view_track_video")} className="h-[76px] max-md:h-[104px]" contentRef={videoLaneRef}>
            {visibleClips.map(({ clip, index }) => {
              const width = clip.id === draggedClip?.id && trimPreview ? (trimPreview.source_out - trimPreview.source_in + clip.hold) * pps : clip.duration * pps;
              const moving = gesture?.dragging && gesture.kind === "move" && gesture.id === clip.id && Math.abs(gesture.dx) >= CLICK_SLOP;
              const scheduled = schedule.get(clip.id);
              return (
                <ClipBlock
                  key={clip.id}
                  clip={clip}
                  clipIndex={index}
                  left={clip.start * pps}
                  width={width}
                  moveDx={moving ? gesture.dx : 0}
                  missing={(scheduled?.missing_us ?? 0) / 1e6}
                  thumbnail={clip.unit_id ? thumbs.get(clip.unit_id) : clip.media_type === "image" && scheduled?.video_path
                    ? API.getFileUrl(session.project, scheduled.video_path, clip.content_version_id, { width: 160 }) : null}
                  image={!!scheduled?.is_image}
                  pps={pps}
                  selected={selected?.kind === "clip" && selected.id === clip.id}
                  moving={!!moving}
                  editable={editable}
                  onActivate={onActivateClip}
                  onBegin={onBeginGesture}
                  handlers={gestureHandlers}
                />
              );
            })}
            {showCuts && visibleClips.map(({ clip, index }) => {
              const next = readout.clips[index + 1];
              if (!next) return null;
              const width = Math.min(24, Math.min(clip.duration, next.duration) * pps - 2);
              return (width >= 12 || clip.transition_to_next) && (
                <CutTransition
                  key={clip.id}
                  clipId={clip.id}
                  transitionType={clip.transition_to_next?.type ?? null}
                  disabled={!editable}
                  left={next.start * pps}
                  width={Math.max(14, width)}
                  adjacent={selected?.kind === "clip" && (selected.id === clip.id || selected.id === next.id)}
                  open={openCut?.clipId === clip.id && !!openCutClip}
                  onToggle={onToggleCut}
                />
              );
            })}
            {moveTarget ? <span aria-hidden className="absolute inset-y-0 w-0.5 bg-primary" style={{ left: `${moveTarget.x}px` }} /> : null}
          </Lane>
          <Lane label={t("edit_view_track_narration")} className="h-10">
            {visibleNarrations.map((item) => {
              const startSec = item.start_us / 1e6;
              return (
                <NarrationTrackItem
                  key={`n-${item.clip_id}`}
                  clipId={item.clip_id}
                  left={startSec * pps}
                  duration={item.duration_us / 1e6}
                  width={(item.duration_us / 1e6) * pps}
                  selected={selected?.kind === "clip" && selected.id === item.clip_id}
                  label={t("edit_narration_item", { clip: timecode(startSec) })}
                  audioUrl={API.getFileUrl(session.project, item.audio_path, fingerprints[item.audio_path] ?? null)}
                  onSelect={onSelectClip}
                />
              );
            })}
          </Lane>
          <Lane label={t("edit_view_track_subtitles")} className="h-9">
            {visibleSubtitles.map((item) => (
              <SubtitleTrackItem
                key={`s-${item.clip_id}-${item.sentence}`}
                item={item}
                left={(item.start_us / 1e6) * pps}
                width={(item.duration_us / 1e6) * pps}
                selected={selected?.kind === "subtitle" && selected.clipId === item.clip_id && selected.index === item.sentence}
                onSelect={onSelectSubtitle}
              />
            ))}
          </Lane>
          {visibleAudioLanes.map((laneItems, lane) => (
          <Lane key={lane} label={t("edit_audio") + " " + (lane + 1)} className="h-11">
            {laneItems.map((item) => {
              const active = gesture?.dragging && gesture.id === item.id ? audioMoved(item, gesture.kind, gesture.dx / pps, duration) : null;
              const start = active?.start ?? item.start;
              const audio = sounds.get(item.id);
              const sourceIn = active?.source_in ?? item.source_in;
              const end = Math.min(start + ((active?.source_out ?? item.source_out) - sourceIn), duration);
              return (
                <AudioBlock
                  key={item.id}
                  item={item}
                  url={audio && API.getFileUrl(session.project, audio.audio_path, fingerprints[audio.audio_path] ?? null)}
                  sourceIn={sourceIn}
                  duration={end - start}
                  fadeIn={(audio?.fade_in_us ?? item.fade_in * 1e6) / 1e6}
                  fadeOut={(audio?.fade_out_us ?? item.fade_out * 1e6) / 1e6}
                  left={start * pps}
                  width={(end - start) * pps}
                  selected={selected?.kind === "audio" && selected.id === item.id}
                  editable={editable}
                  onActivate={onSelectAudio}
                  onBegin={onBeginGesture}
                  handlers={gestureHandlers}
                />
              );
            })}
          </Lane>))}
          <PlayheadOverlay player={player} pps={pps} />
        </div>
        </div>
      </div>
      {openCut && openCutClip ? (
        <CutTransitionPopover
          key={openCut.clipId}
          clip={openCutClip}
          anchor={openCut.anchor}
          disabled={!editable}
          onClose={onCloseCut}
          onCommitTransition={onCommitTransition}
        />
      ) : null}
    </section>
  );
});

function Lane({ label, className, contentRef, children }: {
  label?: string; className: string; contentRef?: RefObject<HTMLDivElement | null>; children: ReactNode;
}) {
  return <div className={cn("relative -ml-24 border-b border-border max-md:-ml-12", className)}>
    <div className="sticky left-0 z-sticky flex h-full w-24 items-center border-r bg-card px-2 text-xs text-muted-foreground max-md:w-12 max-md:justify-center max-md:px-0.5">
      <span className="truncate" title={label}>{label}</span>
    </div>
    <div ref={contentRef} className="absolute inset-y-0 right-0 left-24 max-md:left-12">{children}</div>
  </div>;
}

type Handlers = Pick<HTMLAttributes<HTMLElement>, "onPointerMove" | "onPointerUp" | "onPointerCancel" | "onLostPointerCapture">;

// 触摸片段本身交给浏览器滚动，只有抬手产生 click 才选中。鼠标仍可从任意位置拖动。
function useClipPress(activate: () => void, begin: (event: PointerEvent<HTMLElement>) => void) {
  const tapping = useRef(false);
  return {
    onPointerDownCapture(event: PointerEvent<HTMLButtonElement>) {
      tapping.current = event.pointerType === "touch" && event.target === event.currentTarget;
    },
    onPointerDown(event: PointerEvent<HTMLButtonElement>) {
      if (!tapping.current) begin(event);
    },
    onClick(event: React.MouseEvent) {
      if (event.detail === 0 || tapping.current) activate();
    },
  };
}

const ClipBlock = memo(function ClipBlock({
  clip,
  clipIndex,
  left,
  width,
  moveDx,
  missing, thumbnail, image,
  pps,
  selected,
  moving,
  editable,
  onActivate,
  onBegin,
  handlers,
}: {
  clip: EditClip;
  clipIndex: number;
  left: number;
  width: number;
  moveDx: number;
  missing: number; thumbnail?: string | null; image: boolean;
  pps: number;
  selected: boolean;
  moving: boolean;
  editable: boolean;
  onActivate: (clip: EditClip) => void;
  onBegin: (kind: GestureKind, id: string, event: PointerEvent<HTMLElement>) => void;
  handlers: Handlers;
}) {
  const { t } = useTranslation("dashboard");
  const press = useClipPress(() => onActivate(clip), event => onBegin("move", clip.id, event));
  const problem = clip.status !== "ready";
  const label = t("edit_clip_item", {
    clip: clipLabel(clip), duration: formatSeconds(clip.duration),
    status: problem ? t(`edit_clip_status_${clip.status}`) : t(image ? "edit_kind_image" : "edit_kind_video"),
  });
  const trimmable = editable && width >= HANDLE_THRESHOLD && !!clip.trim && clip.status !== "unit_deleted" && clip.status !== "range_unknown" && clip.status !== "missing";

  return (
    <button
      type="button"
      {...press}
      aria-pressed={selected}
      aria-label={label}
      title={label}
      data-clip-id={clip.id}
      data-clip-index={clipIndex}
      data-touch-trim={width >= TOUCH_TRIM_WIDTH || undefined}
      data-status={clip.status}
      {...handlers}
      className={cn(
        "absolute top-(--trim-top) max-md:top-[42px] bottom-1 select-none overflow-hidden rounded-sm border text-left text-xs text-white",
        width === 0 && "z-sticky h-3 min-w-3",
        problem ? "border-dashed border-warn bg-muted" : "border-black/30 bg-unit-clip",
        selected && "ring-2 ring-primary",
        "focus-visible:z-sticky",
        moving && "z-sticky opacity-80 shadow-overlay",
        "cursor-pointer",
      )}
      style={{
        left: `${left}px`,
        width: `${blockWidth(width)}px`,
        transform: moveDx ? `translate3d(${moveDx}px, 0, 0)` : undefined,
        "--unit-hue": unitHue(clip.unit_id ?? clip.material_id ?? clip.id),
        "--trim-top": `${TRIM_TOP}px`,
      } as CSSProperties}
    >
      <TrackClipVideo clip={clip} thumbnail={thumbnail} image={image} />
      {missing > 0 && missing < clip.duration - clip.hold && !image && clip.trim ? (
        <span
          aria-hidden
          className="pointer-events-none absolute inset-y-0 bg-warn/40"
          style={{ left: `${(clip.duration - clip.hold - missing) * pps}px`, width: `${missing * pps}px` }}
        />
      ) : null}
      {clip.hold > 0 ? (
        <span aria-hidden className="pointer-events-none absolute inset-y-0 right-0 border-l border-white/60 bg-white/15" style={{ width: `${clip.hold * pps}px` }} />
      ) : null}
      {selected && editable && width >= TOUCH_MOVE_WIDTH && <span aria-hidden className="edit-move"><GripVertical /></span>}
      {trimmable ? (
        <>
          {clip.media_type !== "image" && <span
            aria-hidden
            data-handle="in"
            onPointerDown={(event) => onBegin("trim-in", clip.id, event)}
            className="edit-trim absolute inset-y-0 left-0 w-1.5 touch-none cursor-ew-resize hover:bg-white/60"
          />}
          <span
            aria-hidden
            data-handle="out"
            onPointerDown={(event) => onBegin("trim-out", clip.id, event)}
            className="edit-trim absolute inset-y-0 right-0 w-1.5 touch-none cursor-ew-resize hover:bg-white/60"
          />
        </>
      ) : null}
    </button>
  );
});

const AudioBlock = memo(function AudioBlock({
  item, url, sourceIn, fadeIn, fadeOut, duration,
  left,
  width,
  selected,
  editable,
  onActivate,
  onBegin,
  handlers,
}: {
  item: AudioClip; url?: string; sourceIn: number; fadeIn: number; fadeOut: number; duration: number;
  left: number;
  width: number;
  selected: boolean;
  editable: boolean;
  onActivate: (id: string) => void;
  onBegin: (kind: GestureKind, id: string, event: PointerEvent<HTMLElement>) => void;
  handlers: Handlers;
}) {
  const { t } = useTranslation("dashboard");
  const press = useClipPress(() => onActivate(item.id), event => onBegin("audio-move", item.id, event));
  return (
    <button
      type="button"
      {...press}
      aria-pressed={selected}
      aria-label={t("edit_audio_item", { clip: timecode(item.start), name: t(`edit_role_${item.role}`) + " · " + (item.name || t("edit_clip_status_missing")) })}
      data-touch-trim={width >= TOUCH_TRIM_WIDTH || undefined}
      data-audio-id={item.id} data-lane={item.lane} data-status={item.status}
      {...handlers}
      className={cn(
        "absolute inset-y-1 select-none overflow-hidden flex items-center rounded-sm border border-border bg-emerald-500/20 text-emerald-800 dark:text-emerald-200 text-xs",
        item.status === "missing" && "border-dashed border-warn bg-muted",
        selected && "ring-2 ring-primary",
        "focus-visible:z-sticky",
        "cursor-pointer",
      )}
      style={{ left: `${left}px`, width: `${blockWidth(width)}px` }}
    >
      <TrackClipAudio url={url} sourceIn={sourceIn} width={width} duration={duration} fadeIn={fadeIn} fadeOut={fadeOut} />
      <span className="pointer-events-none relative mx-2 min-w-0 truncate rounded bg-card/85 px-1.5"><b>{t(`edit_role_${item.role}`)}</b> · {item.name || t("edit_clip_status_missing")}</span>
      {selected && editable && width >= TOUCH_MOVE_WIDTH && <span aria-hidden className="edit-move"><GripVertical /></span>}
      {editable && width >= HANDLE_THRESHOLD && item.source_duration !== null && item.source_duration > minAudio(item) ? (
        <>
          <span aria-hidden onPointerDown={(event) => onBegin("audio-in", item.id, event)} data-handle="in" className="edit-trim absolute inset-y-0 left-0 w-1.5 touch-none cursor-ew-resize hover:bg-foreground/30" />
          <span aria-hidden onPointerDown={(event) => onBegin("audio-out", item.id, event)} data-handle="out" className="edit-trim absolute inset-y-0 right-0 w-1.5 touch-none cursor-ew-resize hover:bg-foreground/30" />
        </>
      ) : null}
    </button>
  );
});

const TRACK_ITEM_BASE_CLASS =
  "absolute inset-y-1 cursor-pointer truncate rounded-xs border border-border px-1 text-left text-xs leading-4 focus-visible:z-sticky";

const NarrationTrackItem = memo(function NarrationTrackItem({
  clipId,
  left,
  width,
  duration,
  selected,
  label,
  audioUrl,
  onSelect,
}: {
  clipId: string;
  left: number;
  width: number;
  duration: number;
  selected: boolean;
  label: string;
  audioUrl: string;
  onSelect: (clipId: string) => void;
}) {
  return (
    <button
      type="button"
      title={label}
      aria-label={label}
      aria-pressed={selected}
      onClick={() => onSelect(clipId)}
      className={cn(TRACK_ITEM_BASE_CLASS, selected && "ring-2 ring-primary", "bg-sky-500/20 text-sky-800 dark:text-sky-200")}
      style={{ left: `${left}px`, width: `${Math.max(width - 1, 4)}px` }}
    >
      <TrackClipAudio url={audioUrl} duration={duration} width={width} />
    </button>
  );
});

const SubtitleTrackItem = memo(function SubtitleTrackItem({
  item,
  left,
  width,
  selected,
  onSelect,
}: {
  item: EditTimelinePreviewMedia["schedule"]["subtitles"][number];
  left: number;
  width: number;
  selected: boolean;
  onSelect: (clipId: string, index: number, source: string) => void;
}) {
  const source = item.source_text ?? item.text;
  return (
    <button
      type="button"
      title={item.text}
      aria-label={item.text}
      aria-pressed={selected}
      onClick={() => onSelect(item.clip_id, item.sentence, source)}
      className={cn(
        TRACK_ITEM_BASE_CLASS,
        selected && "ring-2 ring-primary",
        item.source_text ? "border-primary bg-primary/15" : "bg-violet-500/15 text-violet-900 dark:text-violet-200",
      )}
      style={{ left: `${left}px`, width: `${Math.max(width - 1, 4)}px` }}
    >
      {item.text}
    </button>
  );
});
