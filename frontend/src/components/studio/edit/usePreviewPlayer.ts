import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { EditTimelinePreviewMedia } from "@/types/edit-timeline";
import { audioPreload, mediaWaiting, syncAudio, type AudioPlacement } from "./audio-sync";

/**
 * 剪辑预览的播放器：原生 <video> 槽池按「资源 + 不可变内容版本」复用，最多保留 POOL_LIMIT 个，按最近使用淘汰。
 *
 * - 只播服务端排好的时间安排（整数微秒换算成秒），不在客户端推算切点。
 * - 出新修订时，安排里仍引用同一内容版本的片段继续用原槽和已缓冲的数据；换版本得到新键、新槽，安排里不再引用的旧槽立即释放。
 * - 换片、跳转、淘汰与卸载时，非当前槽一律暂停并静音；迟到的 play() 结果按代次作废，避免旧槽残音。
 */
export const POOL_LIMIT = 4;
const DRIFT_RESEEK = 0.25;
const PRELOAD_AHEAD = 2;
const FRAME = 1 / 30;

type ScheduleClip = EditTimelinePreviewMedia["schedule"]["clips"][number];

export interface PreviewClip {
  clipId: string;
  unitId: string;
  start: number;
  /** 画面可播到的时刻；之后到 holdStart 之间是缺片的尾段。 */
  pictureEnd: number;
  holdStart: number;
  end: number;
  sourceIn: number;
  volume: number;
  fadeIn: number;
  fadeOut: number;
  isImage: boolean;
  /** 槽池键：资源 + 不可变内容版本；没有可播素材时为 null。 */
  key: string | null;
  url: string | null;
}

export function previewClips(
  media: EditTimelinePreviewMedia | null,
  urlFor: (clip: ScheduleClip) => string | null,
): PreviewClip[] {
  if (!media) return [];
  return media.schedule.clips.map((clip) => {
    const start = clip.start_us / 1e6;
    const holdStart = (clip.start_us + clip.source_duration_us) / 1e6;
    const url = clip.video_path ? urlFor(clip) : null;
    return {
      clipId: clip.clip_id,
      unitId: clip.unit_id,
      start,
      pictureEnd: clip.is_image ? holdStart : (clip.start_us + clip.source_duration_us - clip.missing_us) / 1e6,
      holdStart,
      end: holdStart + clip.hold_us / 1e6,
      sourceIn: clip.source_in_us / 1e6,
      volume: clip.volume,
      fadeIn: clip.fade_in_us / 1e6,
      fadeOut: clip.fade_out_us / 1e6,
      isImage: clip.is_image,
      key: url ? `${clip.video_path}#${clip.content_version_id ?? clip.video_version ?? ""}` : null,
      url,
    };
  });
}

export function fadeOpacity(clip: PreviewClip, t: number): number {
  let opacity = 1;
  if (clip.fadeIn > 0) opacity = Math.min(opacity, (t - clip.start) / clip.fadeIn);
  if (clip.fadeOut > 0) opacity = Math.min(opacity, (clip.end - t) / clip.fadeOut);
  return Math.min(Math.max(opacity, 0), 1);
}

interface Slot {
  key: string;
  element: HTMLVideoElement;
  used: number;
  /** 每次请求播放或暂停时加一；play() 兑现时代次已变说明它已不该出声。 */
  generation: number;
}

export interface PreviewPlayer {
  t: number;
  duration: number;
  playing: boolean;
  buffering: boolean;
  blocked: boolean;
  active: PreviewClip | null;
  clips: PreviewClip[];
  /** 挂到预览画面容器上；视频槽在其中按需创建。 */
  attachStage: (node: HTMLDivElement | null) => void;
  play: () => void;
  pause: () => void;
  toggle: () => void;
  seek: (t: number) => void;
}

function silence(slot: Slot) {
  slot.generation += 1;
  slot.element.pause();
  slot.element.muted = true;
}

function release(slot: Slot) {
  silence(slot);
  slot.element.removeAttribute("src");
  slot.element.load();
  slot.element.remove();
}

export function usePreviewPlayer(
  media: EditTimelinePreviewMedia | null,
  urlFor: (clip: ScheduleClip) => string | null,
  audio: readonly AudioPlacement[],
  audioUrl: (placement: AudioPlacement) => string | null,
): PreviewPlayer {
  const clips = useMemo(() => previewClips(media, urlFor), [media, urlFor]);
  const duration = media ? media.schedule.duration_us / 1e6 : 0;
  const stageRef = useRef<HTMLDivElement | null>(null);
  const attachStage = useCallback((node: HTMLDivElement | null) => {
    stageRef.current = node;
  }, []);
  const pool = useRef(new Map<string, Slot>());
  const audioPool = useRef(new Map<string, HTMLAudioElement>());
  const clock = useRef({ t: 0, playing: false, last: 0, frame: 0 });
  const [t, setT] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [buffering, setBuffering] = useState(false);
  const [blocked, setBlocked] = useState(false);
  const clipsRef = useRef(clips);
  const audioRef = useRef(audio);
  const durationRef = useRef(duration);

  const slotFor = useCallback((clip: PreviewClip, protect: ReadonlySet<string>): Slot | null => {
    if (!clip.key || !clip.url || clip.isImage) return null;
    const existing = pool.current.get(clip.key);
    if (existing) {
      existing.used = performance.now();
      return existing;
    }
    const stage = stageRef.current;
    if (!stage) return null;
    if (pool.current.size >= POOL_LIMIT) {
      const victim = [...pool.current.values()].filter((slot) => !protect.has(slot.key)).sort((a, b) => a.used - b.used)[0];
      if (victim) {
        release(victim);
        pool.current.delete(victim.key);
      }
    }
    const element = document.createElement("video");
    element.className = "invisible absolute inset-0 size-full object-contain";
    element.playsInline = true;
    element.preload = "auto";
    element.muted = true;
    element.dataset.slotKey = clip.key;
    element.src = clip.url;
    stage.prepend(element);
    const slot: Slot = { key: clip.key, element, used: performance.now(), generation: 0 };
    pool.current.set(clip.key, slot);
    return slot;
  }, []);

  /** 把所有媒体对齐到时刻 at：当前槽可见、按需播放，下一段预载，其余槽暂停静音。 */
  const align = useCallback(
    (at: number, running: boolean): boolean => {
      const list = clipsRef.current;
      const index = list.findIndex((clip) => at >= clip.start && at < clip.end);
      const current = index >= 0 ? list[index] : null;
      const next = list.slice(index + 1).find((clip) => clip.key && !clip.isImage && clip.key !== current?.key) ?? null;
      const protect = new Set([current?.key, next?.key].filter((key): key is string => !!key));
      const active = current ? slotFor(current, protect) : null;
      let waiting = false;
      for (const slot of pool.current.values()) {
        const isActive = slot === active;
        slot.element.classList.toggle("invisible", !isActive);
        slot.element.dataset.active = String(isActive);
        if (!isActive) silence(slot);
      }
      if (current && active) {
        const element = active.element;
        const inPicture = at < current.pictureEnd;
        const target = inPicture
          ? current.sourceIn + (at - current.start)
          : current.sourceIn + Math.max(current.pictureEnd - current.start - FRAME, 0);
        element.style.opacity = String(fadeOpacity(current, at));
        if (Math.abs(element.currentTime - target) > DRIFT_RESEEK || (!running && Math.abs(element.currentTime - target) > FRAME / 2)) {
          element.currentTime = target;
        }
        element.volume = Math.min(Math.max(current.volume * fadeOpacity(current, at), 0), 1);
        const shouldPlay = running && inPicture;
        if (shouldPlay && element.paused) {
          const generation = ++active.generation;
          element.muted = false;
          void element.play()?.then(
            () => {
              if (active.generation !== generation) element.pause();
            },
            (error: unknown) => {
              if ((error as { name?: string } | null)?.name === "NotAllowedError" && active.generation === generation) setBlocked(true);
            },
          );
        } else if (!shouldPlay && !element.paused) {
          active.generation += 1;
          element.pause();
        }
        waiting = shouldPlay && mediaWaiting({ readyState: element.readyState, seeking: element.seeking, errored: !!element.error, ended: element.ended });
      }
      if (next && next.start - at <= PRELOAD_AHEAD) {
        const upcoming = slotFor(next, protect);
        if (upcoming && Math.abs(upcoming.element.currentTime - next.sourceIn) > FRAME && !upcoming.element.seeking) {
          upcoming.element.currentTime = next.sourceIn;
        }
      }
      const placed = new Set(audioRef.current.map((placement) => placement.id));
      for (const [id, element] of audioPool.current) {
        if (placed.has(id)) continue;
        element.pause();
        element.removeAttribute("src");
        audioPool.current.delete(id);
      }
      for (const placement of audioRef.current) {
        const url = audioUrl(placement);
        if (!url) continue;
        let element = audioPool.current.get(placement.id);
        if (!element) {
          element = new Audio();
          element.preload = "none";
          audioPool.current.set(placement.id, element);
        }
        const preload = audioPreload(placement, at);
        if (preload === "auto" && element.getAttribute("src") !== url) element.src = url;
        const directive = syncAudio(placement, at, running, {
          currentTime: element.currentTime,
          paused: element.paused,
          seeking: element.seeking,
          ended: element.ended,
        });
        element.volume = directive.volume;
        element.playbackRate = directive.playbackRate;
        if (directive.seekTo !== null && element.getAttribute("src")) element.currentTime = directive.seekTo;
        if (directive.play && element.paused && element.getAttribute("src")) void element.play()?.catch(() => {});
        if (!directive.play && !element.paused) element.pause();
      }
      return waiting;
    },
    [audioUrl, slotFor],
  );

  const stopLoop = useCallback(() => {
    cancelAnimationFrame(clock.current.frame);
    clock.current.playing = false;
    setPlaying(false);
    setBuffering(false);
  }, []);

  // 帧回调经 ref 自调度，始终用最新的 align。
  const step = useRef<() => void>(() => {});
  const loop = useCallback(() => step.current(), []);
  useEffect(() => {
    step.current = () => {
      const state = clock.current;
      if (!state.playing) return;
      const now = performance.now();
      const elapsed = (now - state.last) / 1000;
      state.last = now;
      const waiting = align(state.t, true);
      setBuffering(waiting);
      if (!waiting) state.t = Math.min(state.t + elapsed, durationRef.current);
      setT(state.t);
      if (state.t >= durationRef.current) {
        stopLoop();
        align(state.t, false);
        return;
      }
      state.frame = requestAnimationFrame(loop);
    };
  }, [align, loop, stopLoop]);

  const play = useCallback(() => {
    const state = clock.current;
    if (state.playing || !clipsRef.current.length) return;
    if (state.t >= durationRef.current) state.t = 0;
    setBlocked(false);
    state.playing = true;
    state.last = performance.now();
    setPlaying(true);
    state.frame = requestAnimationFrame(loop);
  }, [loop]);

  const pause = useCallback(() => {
    stopLoop();
    align(clock.current.t, false);
  }, [align, stopLoop]);

  const seek = useCallback(
    (to: number) => {
      const state = clock.current;
      state.t = Math.min(Math.max(to, 0), durationRef.current);
      state.last = performance.now();
      setT(state.t);
      align(state.t, state.playing);
    },
    [align],
  );

  useEffect(() => {
    clipsRef.current = clips;
    audioRef.current = audio;
    durationRef.current = duration;
    const state = clock.current;
    if (state.t > duration) state.t = duration;
    // 安排里已不再引用的槽（换版、删片段）立即释放，旧画面与旧声音都不会再出现。
    const keys = new Set(clips.map((clip) => clip.key));
    for (const [key, slot] of pool.current) {
      if (keys.has(key)) continue;
      release(slot);
      pool.current.delete(key);
    }
    // 新修订或换版后立刻按新安排对齐；不再被引用的槽保持静音，等淘汰。
    align(state.t, state.playing);
  }, [align, audio, clips, duration]);

  useEffect(() => {
    const slots = pool.current;
    const sounds = audioPool.current;
    const state = clock.current;
    return () => {
      cancelAnimationFrame(state.frame);
      state.playing = false;
      for (const slot of slots.values()) release(slot);
      slots.clear();
      for (const element of sounds.values()) {
        element.pause();
        element.removeAttribute("src");
        element.load();
      }
      sounds.clear();
    };
  }, []);

  const active = useMemo(() => clips.find((clip) => t >= clip.start && t < clip.end) ?? null, [clips, t]);
  return {
    t,
    duration,
    playing,
    buffering,
    blocked,
    active,
    clips,
    attachStage,
    play,
    pause,
    toggle: () => (clock.current.playing ? pause() : play()),
    seek,
  };
}
