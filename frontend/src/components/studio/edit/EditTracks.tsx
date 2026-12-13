import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type HTMLAttributes, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { Minus, Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { EditBgmClip, EditClip, TimelineOperation } from "@/types/edit-timeline";
import { MIN_PICTURE, canSplit, roundMs, sourceLimit, splitOperations } from "./edit-operations";
import { useEditSession, type EditView } from "./edit-session";
import { formatSeconds, rulerStep, unitHue } from "./timeline-format";
import type { PreviewPlayer } from "./usePreviewPlayer";

/**
 * 受控四轨：视频、旁白、字幕、音乐。拖动只在本地试排（改动宽度与位置的显示），
 * 松手时把整个手势作为一批操作提交一次；Esc 或指针被系统取消时放弃，不落稿。
 */
const ZOOMS = [12, 24, 48, 96, 192] as const;
/** 片段块窄于此宽度时不显示转场名，转场仍在检查器中可见。 */
const BADGE_MIN_WIDTH = 64;

/** 让整条时间线（另留 1 秒）放进轨道内容区可见宽度的最大缩放档；宽度未知时取中档。 */
function fitZoom(width: number, duration: number): number {
  if (width <= 0) return 2;
  let fits = 0;
  ZOOMS.forEach((pps, index) => {
    if ((duration + 1) * pps <= width) fits = index;
  });
  return fits;
}
const MIN_BLOCK = 14;
const CLICK_SLOP = 4;
const MIN_BGM = 1;

type GestureKind = "move" | "trim-in" | "trim-out" | "bgm-move" | "bgm-in" | "bgm-out";
interface Gesture {
  view: EditView;
  zoom: number;
  kind: GestureKind;
  id: string;
  originX: number;
  dx: number;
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
  if (kind === "trim-in") {
    return { source_in: roundMs(clamp(trim.source_in + delta, 0, trim.source_out - MIN_PICTURE)), source_out: trim.source_out };
  }
  return { source_in: trim.source_in, source_out: roundMs(clamp(trim.source_out + delta, trim.source_in + MIN_PICTURE, limit)) };
}

function bgmMoved(item: EditBgmClip, kind: GestureKind, delta: number, duration: number) {
  const length = item.source_out - item.source_in;
  if (kind === "bgm-move") return { start: roundMs(clamp(item.start + delta, 0, Math.max(duration - 0.001, 0))) };
  if (kind === "bgm-in") {
    const shift = clamp(delta, -Math.min(item.source_in, item.start), length - MIN_BGM);
    return { start: roundMs(item.start + shift), source_in: roundMs(item.source_in + shift) };
  }
  return { source_out: roundMs(clamp(item.source_out + delta, item.source_in + MIN_BGM, item.source_out + 3600)) };
}

function moveDestination(gesture: Gesture) {
  const { readout } = gesture.view;
  const pps = ZOOMS[gesture.zoom];
  if (gesture.kind !== "move") return null;
  const others = readout.clips.filter((clip) => clip.id !== gesture.id);
  const dragged = readout.clips.find((clip) => clip.id === gesture.id);
  if (!dragged) return null;
  const center = (dragged.start + dragged.duration / 2) * pps + gesture.dx;
  const gap = others.filter((clip) => (clip.start + clip.duration / 2) * pps < center).length;
  return { gap, after: gap === 0 ? null : others[gap - 1].id, x: gap === 0 ? 0 : (others[gap - 1].start + others[gap - 1].duration) * pps };
}

export function EditTracks({ view, player }: { view: EditView; player: PreviewPlayer }) {
  const { t } = useTranslation("dashboard");
  const session = useEditSession();
  // 首次挂载时按轨道区宽度自适应；作者手动缩放后以手动档为准。
  const [manualZoom, setManualZoom] = useState<number | null>(null);
  const [trackWidth, setTrackWidth] = useState(0);
  // 内容区与标签列同源：可见宽度取滚动容器宽度减去内容区实际偏移（标签列随根字号变化）。
  const measure = useCallback((node: HTMLDivElement | null) => {
    const scroller = node?.closest<HTMLElement>('[data-testid="edit-tracks"]');
    if (node && scroller) setTrackWidth((width) => width || scroller.clientWidth - node.offsetLeft);
  }, []);
  const [gesture, setGesture] = useState<Gesture | null>(null);
  const gestureRef = useRef<Gesture | null>(null);
  // 试排和松手都按手势开始时的顺序、区间和像素比例计算。SSE 重读仍在后台进行。
  const { readout, media } = gesture?.view ?? view;
  // 检查器有未保存输入时只换选中项（先询问保存或放弃），不开始拖动或快捷键编辑。
  const editable = !session.readOnly && !session.saving && !session.draft && !session.subtitleInput && !session.numericInput;
  const duration = readout.duration;
  const zoom = gesture?.zoom ?? manualZoom ?? fitZoom(trackWidth, duration);
  const pps = ZOOMS[zoom];
  const selected = session.selection;

  const missing = useMemo(() => new Map(media?.schedule.clips.map((clip) => [clip.clip_id, clip.missing_us / 1e6])), [media]);

  // 拖动中的本地试排：被拖片段的新宽度，以及其后片段随之平移的量。
  const draggedClip = gesture && (gesture.kind === "trim-in" || gesture.kind === "trim-out") ? readout.clips.find((clip) => clip.id === gesture.id) : null;
  const trimPreview = draggedClip && gesture ? trimmed(draggedClip, gesture.kind, gesture.dx / pps) : null;
  const trimShift = draggedClip?.trim && trimPreview
    ? trimPreview.source_out - trimPreview.source_in - (draggedClip.trim.source_out - draggedClip.trim.source_in)
    : 0;
  // 占时为 0 或过短的片段（如未知区间）按最小宽度依次排开，避免叠在同一处无法点选；其后片段随之右移。
  const nudge = useMemo(() => {
    const offsets = new Map<string, number>();
    let extra = 0;
    for (const clip of readout.clips) {
      offsets.set(clip.id, extra);
      extra += Math.max(MIN_BLOCK - clip.duration * pps, 0);
    }
    return { offsets, total: extra };
  }, [pps, readout.clips]);
  const nudgeTotal = nudge.total;
  const totalWidth = Math.max(duration + Math.max(trimShift, 0) + 4, 10) * pps + nudgeTotal;

  const moveTarget = gesture && moveDestination(gesture);

  const finish = async (done: Gesture) => {
    const { readout } = done.view;
    const delta = done.dx / ZOOMS[done.zoom];
    const moveTarget = moveDestination(done);
    let summary = "";
    let operations: TimelineOperation[] = [];
    if (done.kind === "move" && moveTarget) {
      const index = readout.clips.findIndex((clip) => clip.id === done.id);
      const before = index > 0 ? readout.clips[index - 1].id : null;
      if (moveTarget.after !== before) {
        operations = [{ op: "move", clip: done.id, after: moveTarget.after }];
        summary = t("edit_summary_move", { clip: done.id });
      }
    } else if (done.kind === "trim-in" || done.kind === "trim-out") {
      const clip = readout.clips.find((item) => item.id === done.id);
      const trim = clip && trimmed(clip, done.kind, delta);
      if (clip?.trim && trim && (trim.source_in !== clip.trim.source_in || trim.source_out !== clip.trim.source_out)) {
        operations = [{ op: "set_trim", clip: clip.id, trim }];
        summary = t("edit_summary_trim", { clip: clip.id, in: formatSeconds(trim.source_in), out: formatSeconds(trim.source_out) });
      }
    } else {
      const item = readout.bgm.find((bgm) => bgm.id === done.id);
      if (item && Math.abs(delta) > 0.001) {
        operations = [{ op: "set_bgm", clip: item.id, ...bgmMoved(item, done.kind, delta, readout.duration) }];
        summary = t("edit_summary_bgm", { clip: item.id });
      }
    }
    if (operations.length) await session.commit(summary, operations, readout);
  };

  const begin = (kind: GestureKind, id: string) => (event: PointerEvent<HTMLElement>) => {
    if (event.button !== 0 || gestureRef.current) return;
    event.stopPropagation();
    if (kind === "move") session.select({ kind: "clip", id });
    if (kind.startsWith("bgm")) session.select({ kind: "bgm", id });
    if (!editable) return;
    // 部分浏览器点击原生按钮时不会自动聚焦，后续按键应落在刚选中的块上。
    if (event.currentTarget instanceof HTMLButtonElement) event.currentTarget.focus({ preventScroll: true });
    event.currentTarget.setPointerCapture(event.pointerId);
    const next = { view, zoom, kind, id, originX: event.clientX, dx: 0, pointer: event.pointerId };
    gestureRef.current = next;
    setGesture(next);
    session.setTrial(true);
  };
  const onMove = (event: PointerEvent<HTMLElement>) => {
    const current = gestureRef.current;
    if (!current || current.pointer !== event.pointerId) return;
    const next = { ...current, dx: event.clientX - current.originX };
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
    else if (current.kind === "move") {
      const clip = readout.clips.find((item) => item.id === current.id);
      if (clip) player.seek(clip.start);
    }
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

  const seekFrom = (event: PointerEvent<HTMLElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    player.seek((event.clientX - rect.left) / pps);
  };

  const selectedClip = selected?.kind === "clip" ? readout.clips.find((clip) => clip.id === selected.id) : undefined;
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
      const id = selected.kind === "clip" ? event.target.dataset.clipId : event.target.dataset.bgmId;
      if (id !== selected.id) return;
    }
    if (!event.shiftKey && (event.key === "Delete" || event.key === "Backspace")) {
      event.preventDefault();
      void session.commit(t("edit_summary_delete", { clip: selected.id }), [
        selected.kind === "clip" ? { op: "delete", clip: selected.id } : { op: "delete_bgm", clip: selected.id },
      ]);
    } else if (event.key.toLowerCase() === "s" && selectedClip && canSplit(selectedClip, player.t)) {
      event.preventDefault();
      void session.commit(t("edit_summary_split", { clip: selectedClip.id }), splitOperations(selectedClip, player.t));
    }
  };

  const ticks = useMemo(() => {
    // 刻度至少相隔约 48 像素，标签不重叠：rulerStep 在 12 格内取最小的整齐间隔。
    const step = rulerStep((48 / pps) * 12);
    return Array.from({ length: Math.floor((duration + 4) / step) + 1 }, (_, index) => index * step);
  }, [duration, pps]);

  return (
    <section aria-label={t("edit_tracks_aria")} className="flex min-h-0 flex-col gap-1">
      <div className="flex items-center justify-end gap-1">
        <Button variant="ghost" size="icon-sm" aria-label={t("edit_zoom_out")} disabled={zoom === 0} onClick={() => setManualZoom(zoom - 1)}>
          <Minus aria-hidden />
        </Button>
        <Button variant="ghost" size="icon-sm" aria-label={t("edit_zoom_in")} disabled={zoom === ZOOMS.length - 1} onClick={() => setManualZoom(zoom + 1)}>
          <Plus aria-hidden />
        </Button>
      </div>
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- Delete 与 S 只是快捷键，检查器里有同名按钮 */}
      <div
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- 可滚动的轨道区需能用键盘聚焦
        tabIndex={0}
        role="group"
        aria-label={t("edit_tracks_keys")}
        onKeyDown={onKeyDown}
        data-testid="edit-tracks"
        className="focus-ring relative min-h-0 overflow-auto rounded-md border border-border"
      >
        {/* 标签列是外层左内边距；各轨内容与播放头共用内层原点，时间 t 落在 t × pps 处。 */}
        <div className="w-max pl-20">
        <div ref={measure} className="relative w-(--tracks-w)" style={{ "--tracks-w": `${totalWidth}px` } as CSSProperties}>
          <Lane className="h-6">
            <div
              data-testid="edit-ruler"
              title={t("edit_track_ruler")}
              className="absolute inset-0 cursor-col-resize"
              onPointerDown={(event) => {
                event.currentTarget.setPointerCapture(event.pointerId);
                seekFrom(event);
              }}
              onPointerMove={(event) => {
                if (event.buttons === 1) seekFrom(event);
              }}
            >
              {ticks.map((tick) => (
                <span key={tick} className="num absolute left-(--x) text-xs text-muted-foreground" style={{ "--x": `${tick * pps + 2}px` } as CSSProperties}>
                  {formatSeconds(tick)}s
                </span>
              ))}
            </div>
          </Lane>
          <Lane label={t("edit_view_track_video")} className="h-16">
            {readout.clips.map((clip, index) => {
              const shift = draggedClip && readout.clips.indexOf(draggedClip) < index ? trimShift : 0;
              const width = clip.id === draggedClip?.id && trimPreview ? (trimPreview.source_out - trimPreview.source_in + clip.hold) * pps : clip.duration * pps;
              const moving = gesture?.kind === "move" && gesture.id === clip.id;
              return (
                <ClipBlock
                  key={clip.id}
                  clip={clip}
                  left={(clip.start + shift) * pps + (nudge.offsets.get(clip.id) ?? 0) + (moving ? gesture.dx : 0)}
                  width={Math.max(width, MIN_BLOCK)}
                  missing={missing.get(clip.id) ?? 0}
                  pps={pps}
                  selected={selected?.kind === "clip" && selected.id === clip.id}
                  moving={moving}
                  editable={editable}
                  onActivate={() => session.select({ kind: "clip", id: clip.id })}
                  onBody={begin("move", clip.id)}
                  onTrimIn={begin("trim-in", clip.id)}
                  onTrimOut={begin("trim-out", clip.id)}
                  handlers={gestureHandlers}
                />
              );
            })}
            {moveTarget ? <span aria-hidden className="absolute inset-y-0 left-(--x) w-0.5 bg-primary" style={{ "--x": `${moveTarget.x}px` } as CSSProperties} /> : null}
          </Lane>
          <Lane label={t("edit_view_track_narration")} className="h-7">
            {media?.schedule.narrations.map((item) => (
              <TrackItem
                key={`n-${item.clip_id}`}
                left={(item.start_us / 1e6) * pps}
                width={(item.duration_us / 1e6) * pps}
                selected={selected?.kind === "clip" && selected.id === item.clip_id}
                label={t("edit_narration_item", { clip: item.clip_id })}
                onSelect={() => session.select({ kind: "clip", id: item.clip_id })}
                className="bg-primary/20"
              >
                {item.clip_id}
              </TrackItem>
            ))}
          </Lane>
          <Lane label={t("edit_view_track_subtitles")} className="h-7">
            {media?.schedule.subtitles.map((item) => {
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
                  className={item.source_text ? "border-primary bg-primary/15" : "bg-muted"}
                >
                  {item.text}
                </TrackItem>
              );
            })}
          </Lane>
          <Lane label={t("edit_track_music")} className="h-9">
            {readout.bgm.map((item) => {
              const active = gesture && gesture.id === item.id ? bgmMoved(item, gesture.kind, gesture.dx / pps, duration) : null;
              const start = active?.start ?? item.start;
              const sourceIn = active?.source_in ?? item.source_in;
              const end = Math.min(start + ((active?.source_out ?? item.source_out) - sourceIn), duration);
              return (
                <BgmBlock
                  key={item.id}
                  item={item}
                  left={start * pps}
                  width={Math.max((end - start) * pps, MIN_BLOCK)}
                  selected={selected?.kind === "bgm" && selected.id === item.id}
                  editable={editable}
                  onActivate={() => session.select({ kind: "bgm", id: item.id })}
                  onBody={begin("bgm-move", item.id)}
                  onTrimIn={begin("bgm-in", item.id)}
                  onTrimOut={begin("bgm-out", item.id)}
                  handlers={gestureHandlers}
                />
              );
            })}
          </Lane>
          <span
            aria-hidden
            data-testid="edit-playhead"
            className="pointer-events-none absolute inset-y-0 left-(--x) w-px bg-foreground"
            style={{ "--x": `${player.t * pps}px` } as CSSProperties}
          />
        </div>
        </div>
      </div>
    </section>
  );
}

/** 一条轨道：左侧固定标签单行截断，完整名称见悬停提示。 */
function Lane({ label, className, children }: { label?: string; className: string; children: ReactNode }) {
  return (
    <div className={cn("relative border-b border-border last:border-b-0", className)}>
      <span title={label} className="absolute inset-y-0 -left-20 z-sticky flex w-20 items-center bg-card px-2 text-xs text-muted-foreground">
        <span className="truncate">{label}</span>
      </span>
      {children}
    </div>
  );
}

type Handlers = Pick<HTMLAttributes<HTMLElement>, "onPointerMove" | "onPointerUp" | "onPointerCancel" | "onLostPointerCapture">;

// 指针在按下时选中，避免拖动结束的 click 再选一次。键盘和辅助技术通过 detail 为 0 的 click 选中。
function ClipBlock({
  clip,
  left,
  width,
  missing,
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
  missing: number;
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
  const trimmable = editable && !!clip.trim && clip.status !== "unit_deleted" && clip.status !== "range_unknown";
  const badge = width >= BADGE_MIN_WIDTH ? clip.transition_to_next?.type : undefined;
  return (
    <button
      type="button"
      onClick={(event) => { if (event.detail === 0) onActivate(); }}
      aria-pressed={selected}
      aria-label={t("edit_clip_item", { clip: clip.id, unit: clip.unit_id, duration: formatSeconds(clip.duration), status: t(`edit_clip_status_${clip.status}`) })}
      data-clip-id={clip.id}
      data-status={clip.status}
      onPointerDown={onBody}
      {...handlers}
      className={cn(
        "absolute inset-y-1 left-(--x) w-(--w) touch-none select-none overflow-hidden rounded-sm border text-left text-xs text-white",
        problem ? "border-dashed border-warn bg-muted text-foreground" : "border-black/30 bg-unit-clip",
        selected && "ring-2 ring-foreground",
        moving && "z-sticky opacity-80 shadow-overlay",
        editable ? "cursor-grab" : "cursor-pointer",
      )}
      style={{ "--x": `${left}px`, "--w": `${width - 2}px`, "--unit-hue": unitHue(clip.unit_id) } as CSSProperties}
    >
      <span className="pointer-events-none flex h-full flex-col justify-between p-1 leading-tight">
        <span className="flex min-w-0 items-start gap-1">
          <b className={cn("truncate", badge && "shrink-0")}>{clip.id}</b>
          {badge ? (
            <span className="ml-auto min-w-0 truncate rounded-sm bg-black/50 px-1">
              {t(`edit_transition_${badge}`, { defaultValue: badge })}
            </span>
          ) : null}
        </span>
        <span className="num truncate">{clip.unit_id}</span>
      </span>
      {missing > 0 && clip.trim ? (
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
          <span
            aria-hidden
            data-handle="in"
            onPointerDown={onTrimIn}
            {...handlers}
            className="absolute inset-y-0 left-0 w-1.5 cursor-ew-resize bg-white/0 hover:bg-white/60"
          />
          <span
            aria-hidden
            data-handle="out"
            onPointerDown={onTrimOut}
            {...handlers}
            className="absolute inset-y-0 right-0 w-1.5 cursor-ew-resize bg-white/0 hover:bg-white/60"
          />
        </>
      ) : null}
    </button>
  );
}

function BgmBlock({
  item,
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
  item: EditBgmClip;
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
      aria-label={t("edit_bgm_item", { clip: item.id, name: item.name ?? item.bgm_id })}
      data-bgm-id={item.id}
      onPointerDown={onBody}
      {...handlers}
      className={cn(
        "absolute inset-y-1 left-(--x) w-(--w) touch-none select-none overflow-hidden flex items-center rounded-sm border border-border bg-accent px-1.5 text-xs",
        selected && "ring-2 ring-foreground",
        editable ? "cursor-grab" : "cursor-pointer",
      )}
      style={{ "--x": `${left}px`, "--w": `${width - 2}px` } as CSSProperties}
    >
      <span className="pointer-events-none min-w-0 truncate">{item.name ?? item.bgm_id}</span>
      {editable ? (
        <>
          <span aria-hidden onPointerDown={onTrimIn} {...handlers} className="absolute inset-y-0 left-0 w-1.5 cursor-ew-resize hover:bg-foreground/30" />
          <span aria-hidden onPointerDown={onTrimOut} {...handlers} className="absolute inset-y-0 right-0 w-1.5 cursor-ew-resize hover:bg-foreground/30" />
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
        "absolute inset-y-1 left-(--x) w-(--w) truncate rounded-xs border border-border px-1 text-left text-xs leading-4",
        selected && "ring-2 ring-foreground",
        className,
      )}
      style={{ "--x": `${left}px`, "--w": `${Math.max(width - 1, 4)}px` } as CSSProperties}
    >
      {children}
    </button>
  );
}
