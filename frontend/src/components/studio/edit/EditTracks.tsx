import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type HTMLAttributes, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { useProjectsStore } from "@/stores/projects-store";
import { API } from "@/api";
import { cn } from "cn";
import { TimelineToolbar, ZOOMS } from "./TimelineToolbar";
import { CutTransition, TrackClipVideo, TRIM_TOP, useThumbnails } from "./TrackClipVideo";
import { TrackClipAudio } from "./TrackClipAudio";
import type { AudioClip, EditClip, TimelineOperation } from "@/types/edit-timeline";
import { MIN_PICTURE, canSplit, roundMs, sourceLimit, splitOperations } from "./edit-operations";
import { useEditSession, type EditView } from "./edit-session";
import { clipLabel, formatSeconds, rulerStep, timecode, unitHue } from "./timeline-format";
import type { PreviewPlayer } from "./usePreviewPlayer";

/**
 * 受控四轨：视频、旁白、字幕、音乐。拖动只在本地试排（改动宽度与位置的显示），
 * 松手时把整个手势作为一批操作提交一次；Esc 或指针被系统取消时放弃，不落稿。
 */
const FIT_PADDING_SECONDS = 1;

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
  const limit = sourceLimit(clip) ?? trim.source_out;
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
  return { gap, after: gap === 0 ? null : others[gap - 1].id, x: gap === 0 ? 0 : (others[gap - 1].start + others[gap - 1].duration) * pps };
}

export function EditTracks({ view, player }: {
  view: EditView; player: PreviewPlayer;
}) {
  const thumbs = useThumbnails();
  const fingerprints = useProjectsStore((s) => s.assetFingerprints);
  const [snap, setSnap] = useState(true);
  const { t } = useTranslation("dashboard");
  const session = useEditSession();
  // 首次挂载时按轨道区宽度自适应；作者手动缩放后以手动档为准。
  const [manualZoom, setManualZoom] = useState<number | null>(null);
  const [trackWidth, setTrackWidth] = useState(0);
  // 内容区与标签列同源：可见宽度取滚动容器宽度减去内容区实际偏移（标签列随根字号变化）。
  const origin = useRef<HTMLDivElement | null>(null);
  const measure = useCallback((node: HTMLDivElement | null) => {
    origin.current = node;
    const scroller = node?.closest<HTMLElement>('[data-testid="edit-tracks"]');
    if (!node || !scroller) return;
    const update = () => setTrackWidth(scroller.clientWidth - node.offsetLeft);
    update();
    const observer = new ResizeObserver(update);
    observer.observe(scroller);
    return () => observer.disconnect();
  }, []);
  const [gesture, setGesture] = useState<Gesture | null>(null);
  const gestureRef = useRef<Gesture | null>(null);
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
  useLayoutEffect(() => {
    const node = scroller.current;
    if (!node) return;
    const x = player.t * pps;
    const visible = node.clientWidth - (origin.current?.offsetLeft ?? 0);
    // Keep the same time under the playhead while zooming, and page ahead during playback.
    if (previousScale.current !== pps) {
      node.scrollLeft += x - player.t * previousScale.current;
      previousScale.current = pps;
    } else if (!gestureRef.current && player.playing && (x < node.scrollLeft || x > node.scrollLeft + visible - 10)) {
      node.scrollLeft = Math.max(0, x - visible / 4);
    }
  }, [player.t, player.playing, pps]);

  const schedule = useMemo(() => new Map(media.schedule.clips.map((clip) => [clip.clip_id, clip])), [media]);
  const sounds = useMemo(() => new Map(media.schedule.audio_clips.map((clip) => [clip.clip_id, clip])), [media]);

  // 拖动中的本地试排：被拖片段的新宽度，以及其后片段随之平移的量。
  const draggedClip = gesture && (gesture.kind === "trim-in" || gesture.kind === "trim-out") ? readout.clips.find((clip) => clip.id === gesture.id) : null;
  const trimPreview = draggedClip && gesture ? trimmed(draggedClip, gesture.kind, gesture.dx / pps) : null;
  const trimShift = draggedClip?.trim && trimPreview
    ? trimPreview.source_out - trimPreview.source_in - (draggedClip.trim.source_out - draggedClip.trim.source_in)
    : 0;
  // 自适应画布与选档共用尾部留白，手动缩放保留原有的拖动空间。
  const end = duration + Math.max(trimShift, 0);
  const canvasSeconds = manualZoom === null ? end + FIT_PADDING_SECONDS : Math.max(end + 4, 10);
  const totalWidth = canvasSeconds * pps;

  const moveTarget = gesture && Math.abs(gesture.dx) >= CLICK_SLOP && moveDestination(gesture);

  const finish = async (done: Gesture) => {
    const { readout } = done.view;
    const delta = done.dx / pixelsPerSecond(done.zoom);
    const moveTarget = moveDestination(done);
    let summary = "";
    let operations: TimelineOperation[] = [];
    if (done.kind === "move" && moveTarget) {
      const index = readout.clips.findIndex((clip) => clip.id === done.id);
      const before = index > 0 ? readout.clips[index - 1].id : null;
      if (moveTarget.after !== before) {
        operations = [{ op: "move", clip: done.id, after: moveTarget.after }];
        summary = t("edit_summary_move", { clip: clipLabel(readout.clips[index], index) });
      }
    } else if (done.kind === "trim-in" || done.kind === "trim-out") {
      const clip = readout.clips.find((item) => item.id === done.id);
      const trim = clip && trimmed(clip, done.kind, delta);
      if (clip?.trim && trim && (trim.source_in !== clip.trim.source_in || trim.source_out !== clip.trim.source_out)) {
        operations = [{ op: "set_trim", clip: clip.id, trim }];
        summary = t("edit_summary_trim", { clip: clipLabel(clip), in: formatSeconds(trim.source_in), out: formatSeconds(trim.source_out) });
      }
    } else {
      const item = readout.audio_clips.find((sound) => sound.id === done.id);
      const patch = item && audioMoved(item, done.kind, delta, readout.duration);
      if (item && patch) {
        operations = [{ op: "update_audio", clip: item.id, start: patch.start,
          trim: patch.source_in !== undefined || patch.source_out !== undefined
            ? { source_in: patch.source_in ?? item.source_in, source_out: patch.source_out ?? item.source_out } : undefined }];
        summary = t("edit_summary_audio", { clip: item.name || t("edit_audio") });
      }
    }
    if (operations.length) await session.commit(summary, operations, readout);
  };

  const activate = (clip: EditClip, scroll = false) => {
    session.select({ kind: "clip", id: clip.id }, () => {
      player.seek(clip.start, "clip");
      if (scroll && scroller.current) scroller.current.scrollLeft = Math.max(0, clip.start * pps - 24);
    });
  };
  const begin = (kind: GestureKind, id: string) => (event: PointerEvent<HTMLElement>) => {
    if (event.button !== 0 || gestureRef.current) return;
    event.stopPropagation();
    if (kind === "move") {
      const clip = readout.clips.find((item) => item.id === id);
      if (clip) activate(clip);
    }
    if (kind.startsWith("audio")) session.select({ kind: "audio", id });
    if (!editable) return;
    // 试排缩到阈值以下时手柄会卸载。由始终在场的片段按钮接收松手、取消和后续按键。
    const block = event.currentTarget.closest("button");
    if (!block) return;
    block.focus({ preventScroll: true });
    block.setPointerCapture(event.pointerId);
    const next = { view, zoom, kind, id, originX: event.clientX, dx: 0, dragging: false, pointer: event.pointerId };
    gestureRef.current = next;
    setGesture(next);
  };
  const onMove = (event: PointerEvent<HTMLElement>) => {
    const current = gestureRef.current;
    if (!current || current.pointer !== event.pointerId) return;
    let dx = event.clientX - current.originX;
    const reachedSlop = Math.abs(dx) >= CLICK_SLOP;
    if (reachedSlop && !current.dragging) session.setTrial(true);
    if (snap && !event.altKey && reachedSlop && current.kind !== "move") {
      const clip = readout.clips.find((item) => item.id === current.id);
      const item = readout.audio_clips.find((item) => item.id === current.id);
      const edge = clip ? clip.start + (current.kind === "trim-out" ? clip.duration - clip.hold : 0)
        : current.kind === "audio-out" ? item?.end : item?.start;
      if (edge !== undefined) {
        const points = [player.t, duration, ...readout.clips.map((c) => c.start)];
        const closest = points.map((p) => (p - edge) * pps).reduce((a, b) => Math.abs(a - dx) < Math.abs(b - dx) ? a : b);
        if (Math.abs(closest - dx) < 5) dx = closest;
      }
    }
    const next = { ...current, dx, dragging: current.dragging || reachedSlop };
    gestureRef.current = next;
    setGesture(next);
  };
  const onUp = (event: PointerEvent<HTMLElement>) => {
    const current = gestureRef.current;
    if (!current || current.pointer !== event.pointerId) return;
    gestureRef.current = null;
    setGesture(null);
    session.setTrial(false);
    if (Math.abs(current.dx) >= CLICK_SLOP) void finish(current);
  };
  const cancel = (event?: PointerEvent<HTMLElement>) => {
    if (event && event.pointerId !== gestureRef.current?.pointer) return;
    gestureRef.current = null;
    setGesture(null);
    session.setTrial(false);
  };
  const { setTrial } = session;
  useEffect(() => () => setTrial(false), [setTrial]);
  const gestureHandlers = { onPointerMove: onMove, onPointerUp: onUp, onPointerCancel: cancel, onLostPointerCapture: cancel };

  const scrub = useRef<{ pointer: number; offset: number } | null>(null);
  const seekFrom = (event: PointerEvent<HTMLElement>) => {
    if (scrub.current?.pointer !== event.pointerId) return;
    player.seek((event.clientX - event.currentTarget.getBoundingClientRect().left - scrub.current.offset) / pps);
  };
  const startScrub = (event: PointerEvent<HTMLElement>) => {
    if (event.button !== 0 || gestureRef.current || !(event.target instanceof Element) || event.target.closest("button")) return;
    const canvas = event.currentTarget;
    const offset = event.target.closest("[data-knob]") ? event.clientX - canvas.getBoundingClientRect().left - player.t * pps : 0;
    scrub.current = { pointer: event.pointerId, offset };
    canvas.setPointerCapture(event.pointerId);
    canvas.closest<HTMLElement>('[data-testid="edit-tracks"]')?.focus({ preventScroll: true });
    player.pause();
    seekFrom(event);
  };

  const selectedClip = selected?.kind === "clip" ? readout.clips.find((clip) => clip.id === selected.id) : undefined;
  const split = editable && selectedClip && canSplit(selectedClip, player.t)
    ? () => void session.commit(t("edit_summary_split", { clip: clipLabel(selectedClip) }), splitOperations(selectedClip, player.t)) : null;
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
    } else if (event.key.toLowerCase() === "s" && split) {
      event.preventDefault();
      split();
    }
  };

  const ticks = useMemo(() => {
    // 刻度至少相隔约 48 像素，标签不重叠：rulerStep 在 12 格内取最小的整齐间隔。
    const step = rulerStep((48 / pps) * 12);
    return Array.from({ length: Math.floor(canvasSeconds / step) + 1 }, (_, index) => index * step);
  }, [canvasSeconds, pps]);

  return (
    <section aria-label={t("edit_tracks_aria")} className="surface-island @container flex min-h-0 flex-col overflow-hidden pb-1">
      <TimelineToolbar zoom={zoom} setZoom={setManualZoom} snap={snap} toggleSnap={() => setSnap(!snap)} split={split} remove={remove}
        locate={(clip) => activate(clip, true)} />
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- Delete 与 S 只是快捷键，工具栏里有同名按钮 */}
      <div
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- 可滚动的轨道区需能用键盘聚焦
        tabIndex={0}
        role="group"
        aria-label={t("edit_tracks_keys")}
        onKeyDown={onKeyDown}
        ref={scroller}
        data-testid="edit-tracks"
        className="focus-ring relative min-h-0 flex-1 overflow-auto"
      >
        {/* 标签列是外层左内边距；各轨内容与播放头共用内层原点，时间 t 落在 t × pps 处。 */}
        <div className="w-max min-w-full pl-24">
        <div ref={measure} className="relative w-(--tracks-w) min-w-full touch-none" style={{ "--tracks-w": `${totalWidth}px` } as CSSProperties}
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
          <Lane className="h-7">
            <div data-testid="edit-ruler" title={t("edit_track_ruler")} className="edit-ruler absolute inset-0 cursor-col-resize overflow-hidden select-none">
              {ticks.map((tick) => (
                <span key={tick} className="num absolute top-0.5 left-(--x) text-[11px] leading-none text-muted-foreground" style={{ "--x": `${tick * pps + (tick === 0 ? 4 : 2)}px` } as CSSProperties}>
                  {formatSeconds(tick)}s
                </span>
              ))}
            </div>
          </Lane>
          <Lane label={t("edit_view_track_video")} className="h-[76px]">
            {readout.clips.map((clip, index) => {
              const shift = draggedClip && readout.clips.indexOf(draggedClip) < index ? trimShift : 0;
              const width = clip.id === draggedClip?.id && trimPreview ? (trimPreview.source_out - trimPreview.source_in + clip.hold) * pps : clip.duration * pps;
              const moving = gesture?.kind === "move" && gesture.id === clip.id && Math.abs(gesture.dx) >= CLICK_SLOP;
              return (
                <ClipBlock
                  key={clip.id}
                  clip={clip}
                  left={(clip.start + shift) * pps + (moving ? gesture.dx : 0)}
                  width={width}
                  missing={(schedule.get(clip.id)?.missing_us ?? 0) / 1e6}
                  thumbnail={clip.unit_id ? thumbs.get(clip.unit_id) : clip.media_type === "image" && schedule.get(clip.id)?.video_path
                    ? API.getFileUrl(session.project, schedule.get(clip.id)!.video_path, clip.content_version_id, { width: 160 }) : null}
                  image={!!schedule.get(clip.id)?.is_image}
                  pps={pps}
                  selected={selected?.kind === "clip" && selected.id === clip.id}
                  moving={moving}
                  editable={editable}
                  onActivate={() => activate(clip)}
                  onBody={begin("move", clip.id)}
                  onTrimIn={begin("trim-in", clip.id)}
                  onTrimOut={begin("trim-out", clip.id)}
                  handlers={gestureHandlers}
                />
              );
            })}
            {(!gesture || Math.abs(gesture.dx) < CLICK_SLOP) && readout.clips.slice(1).map((next, index) => {
              const clip = readout.clips[index];
              const width = Math.min(24, Math.min(clip.duration, next.duration) * pps - 2);
              return (width >= 12 || clip.transition_to_next) && <CutTransition key={clip.id} clip={clip} disabled={!editable} left={next.start * pps} width={Math.max(14, width)}
                adjacent={selected?.kind === "clip" && (selected.id === clip.id || selected.id === next.id)} />;
            })}
            {moveTarget ? <span aria-hidden className="absolute inset-y-0 left-(--x) w-0.5 bg-primary" style={{ "--x": `${moveTarget.x}px` } as CSSProperties} /> : null}
          </Lane>
          <Lane label={t("edit_view_track_narration")} className="h-10">
            {media.schedule.narrations.map((item) => (
              <TrackItem
                key={`n-${item.clip_id}`}
                left={(item.start_us / 1e6) * pps}
                width={(item.duration_us / 1e6) * pps}
                selected={selected?.kind === "clip" && selected.id === item.clip_id}
                label={t("edit_narration_item", { clip: timecode(item.start_us / 1e6) })}
                onSelect={() => session.select({ kind: "clip", id: item.clip_id })}
                className="bg-sky-500/20 text-sky-800 dark:text-sky-200"
              >
                <TrackClipAudio url={API.getFileUrl(session.project, item.audio_path, fingerprints[item.audio_path] ?? null)} duration={item.duration_us / 1e6} width={item.duration_us / 1e6 * pps} />
              </TrackItem>
            ))}
          </Lane>
          <Lane label={t("edit_view_track_subtitles")} className="h-9">
            {media.schedule.subtitles.map((item) => {
              const source = item.source_text ?? item.text;
              const isSelected = selected?.kind === "subtitle" && selected.clipId === item.clip_id && selected.index === item.sentence;
              return (
                <TrackItem
                  key={`s-${item.clip_id}-${item.sentence}`}
                  left={(item.start_us / 1e6) * pps}
                  width={(item.duration_us / 1e6) * pps}
                  selected={isSelected}
                  label={item.text}
                  onSelect={() => session.select({ kind: "subtitle", clipId: item.clip_id, index: item.sentence, source })}
                  className={item.source_text ? "border-primary bg-primary/15" : "bg-violet-500/15 text-violet-900 dark:text-violet-200"}
                >
                  {item.text}
                </TrackItem>
              );
            })}
          </Lane>
          {Array.from({ length: Math.max(0, ...readout.audio_clips.map(item => item.lane)) + 1 }, (_, lane) => (
          <Lane key={lane} label={t("edit_audio") + " " + (lane + 1)} className="h-11">
            {readout.audio_clips.filter(item => item.lane === lane).map((item) => {
              const active = gesture && gesture.id === item.id ? audioMoved(item, gesture.kind, gesture.dx / pps, duration) : null;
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
                  onActivate={() => session.select({ kind: "audio", id: item.id })}
                  onBody={begin("audio-move", item.id)}
                  onTrimIn={begin("audio-in", item.id)}
                  onTrimOut={begin("audio-out", item.id)}
                  handlers={gestureHandlers}
                />
              );
            })}
          </Lane>))}
          <span
            aria-hidden
            data-testid="edit-playhead"
            className="pointer-events-none absolute inset-y-0 left-0 w-0.5 translate-x-(--x) bg-primary"
            style={{ "--x": `${player.t * pps}px` } as CSSProperties}
          >
            <span data-knob className="pointer-events-auto absolute top-3.5 left-1/2 h-3.5 w-3 -translate-x-1/2 cursor-ew-resize rounded-t-xs rounded-b-full bg-primary shadow-sm" />
          </span>
        </div>
        </div>
      </div>
    </section>
  );
}

/** 一条轨道：左侧固定标签单行截断，完整名称见悬停提示。 */
function Lane({ label, className, children }: {
  label?: string; className: string; children: ReactNode;
}) {
  return <div className={cn("relative -ml-24 border-b border-border", className)}>
    <div className="sticky left-0 z-sticky flex h-full w-24 items-center border-r bg-card px-2 text-xs text-muted-foreground">
      <span className="truncate" title={label}>{label}</span>
    </div>
    <div className="absolute inset-y-0 right-0 left-24">{children}</div>
  </div>;
}

type Handlers = Pick<HTMLAttributes<HTMLElement>, "onPointerMove" | "onPointerUp" | "onPointerCancel" | "onLostPointerCapture">;

// 指针在按下时选中，避免拖动结束的 click 再选一次。键盘和辅助技术通过 detail 为 0 的 click 选中。
function ClipBlock({
  clip,
  left,
  width,
  missing, thumbnail, image,
  pps,
  selected,
  moving,
  editable,
  onActivate,
  onBody,
  onTrimIn,
  onTrimOut,
  handlers,
}: {
  clip: EditClip;
  left: number;
  width: number;
  missing: number; thumbnail?: string | null; image: boolean;
  pps: number;
  selected: boolean;
  moving: boolean;
  editable: boolean;
  onActivate: () => void;
  onBody: (event: PointerEvent<HTMLElement>) => void;
  onTrimIn: (event: PointerEvent<HTMLElement>) => void;
  onTrimOut: (event: PointerEvent<HTMLElement>) => void;
  handlers: Handlers;
}) {
  const { t } = useTranslation("dashboard");
  const problem = clip.status !== "ready";
  const label = t("edit_clip_item", {
    clip: clipLabel(clip), duration: formatSeconds(clip.duration),
    status: problem ? t(`edit_clip_status_${clip.status}`) : t(image ? "edit_kind_image" : "edit_kind_video"),
  });
  const trimmable = editable && width >= HANDLE_THRESHOLD && !!clip.trim && clip.status !== "unit_deleted" && clip.status !== "range_unknown" && clip.status !== "missing";

  return (
    <button
      type="button"
      onClick={(event) => { if (event.detail === 0) onActivate(); }}
      aria-pressed={selected}
      aria-label={label}
      title={label}
      data-clip-id={clip.id}
      data-status={clip.status}
      onPointerDown={onBody}
      {...handlers}
      className={cn(
        "absolute top-(--trim-top) bottom-1 left-(--x) w-(--w) touch-none select-none overflow-hidden rounded-sm border text-left text-xs text-white",
        width === 0 && "z-sticky h-3 min-w-3",
        problem ? "border-dashed border-warn bg-muted" : "border-black/30 bg-unit-clip",
        selected && "ring-2 ring-primary",
        "focus-visible:z-sticky",
        moving && "z-sticky opacity-80 shadow-overlay",
        "cursor-pointer",
      )}
      style={{ "--x": `${left}px`, "--w": `${blockWidth(width)}px`, "--unit-hue": unitHue(clip.unit_id ?? clip.material_id ?? clip.id), "--trim-top": `${TRIM_TOP}px` } as CSSProperties}
    >
      <TrackClipVideo clip={clip} thumbnail={thumbnail} image={image} />
      {missing > 0 && missing < clip.duration - clip.hold && !image && clip.trim ? (
        <span
          aria-hidden
          className="pointer-events-none absolute inset-y-0 left-(--mx) w-(--mw) bg-warn/40"
          style={{ "--mx": `${(clip.duration - clip.hold - missing) * pps}px`, "--mw": `${missing * pps}px` } as CSSProperties}
        />
      ) : null}
      {clip.hold > 0 ? (
        <span aria-hidden className="pointer-events-none absolute inset-y-0 right-0 w-(--hw) border-l border-white/60 bg-white/15" style={{ "--hw": `${clip.hold * pps}px` } as CSSProperties} />
      ) : null}
      {trimmable ? (
        <>
          {clip.media_type !== "image" && <span
            aria-hidden
            data-handle="in"
            onPointerDown={onTrimIn}
            className="absolute inset-y-0 left-0 w-1.5 cursor-ew-resize hover:bg-white/60"
          />}
          <span
            aria-hidden
            data-handle="out"
            onPointerDown={onTrimOut}
            className="absolute inset-y-0 right-0 w-1.5 cursor-ew-resize hover:bg-white/60"
          />
        </>
      ) : null}
    </button>
  );
}

function AudioBlock({
  item, url, sourceIn, fadeIn, fadeOut, duration,
  left,
  width,
  selected,
  editable,
  onActivate,
  onBody,
  onTrimIn,
  onTrimOut,
  handlers,
}: {
  item: AudioClip; url?: string; sourceIn: number; fadeIn: number; fadeOut: number; duration: number;
  left: number;
  width: number;
  selected: boolean;
  editable: boolean;
  onActivate: () => void;
  onBody: (event: PointerEvent<HTMLElement>) => void;
  onTrimIn: (event: PointerEvent<HTMLElement>) => void;
  onTrimOut: (event: PointerEvent<HTMLElement>) => void;
  handlers: Handlers;
}) {
  const { t } = useTranslation("dashboard");
  return (
    <button
      type="button"
      onClick={(event) => { if (event.detail === 0) onActivate(); }}
      aria-pressed={selected}
      aria-label={t("edit_audio_item", { clip: timecode(item.start), name: t(`edit_role_${item.role}`) + " · " + (item.name || t("edit_clip_status_missing")) })}
      data-audio-id={item.id} data-lane={item.lane} data-status={item.status}
      onPointerDown={onBody}
      {...handlers}
      className={cn(
        "absolute inset-y-1 left-(--x) w-(--w) touch-none select-none overflow-hidden flex items-center rounded-sm border border-border bg-emerald-500/20 text-emerald-800 dark:text-emerald-200 text-xs",
        item.status === "missing" && "border-dashed border-warn bg-muted",
        selected && "ring-2 ring-primary",
        "focus-visible:z-sticky",
        "cursor-pointer",
      )}
      style={{ "--x": `${left}px`, "--w": `${blockWidth(width)}px` } as CSSProperties}
    >
      <TrackClipAudio url={url} sourceIn={sourceIn} width={width} duration={duration} fadeIn={fadeIn} fadeOut={fadeOut} />
      <span className="pointer-events-none relative mx-2 min-w-0 truncate rounded bg-card/85 px-1.5"><b>{t(`edit_role_${item.role}`)}</b> · {item.name || t("edit_clip_status_missing")}</span>
      {editable && width >= HANDLE_THRESHOLD && item.source_duration !== null && item.source_duration > minAudio(item) ? (
        <>
          <span aria-hidden onPointerDown={onTrimIn} className="absolute inset-y-0 left-0 w-1.5 cursor-ew-resize hover:bg-foreground/30" />
          <span aria-hidden onPointerDown={onTrimOut} className="absolute inset-y-0 right-0 w-1.5 cursor-ew-resize hover:bg-foreground/30" />
        </>
      ) : null}
    </button>
  );
}

function TrackItem({
  left,
  width,
  selected,
  label,
  onSelect,
  className,
  children,
}: {
  left: number;
  width: number;
  selected: boolean;
  label: string;
  onSelect: () => void;
  className: string;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      title={label}
      aria-label={label}
      aria-pressed={selected}
      onClick={onSelect}
      className={cn(
        "absolute inset-y-1 left-(--x) w-(--w) cursor-pointer truncate rounded-xs border border-border px-1 text-left text-xs leading-4",
        selected && "ring-2 ring-primary",
        "focus-visible:z-sticky",
        className,
      )}
      style={{ "--x": `${left}px`, "--w": `${Math.max(width - 1, 4)}px` } as CSSProperties}
    >
      {children}
    </button>
  );
}
