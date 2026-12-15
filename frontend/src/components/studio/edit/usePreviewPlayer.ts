import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { PreviewSettings } from "./edit-session";
import type { EditTimelinePreviewMedia } from "@/types/edit-timeline";
import { audioPreload, DRIFT_RESEEK, mediaWaiting, syncAudio, type AudioPlacement } from "./audio-sync";

/**
 * 预览只播服务端的时间安排。音视频各缓存 POOL_LIMIT 个槽，按素材版本复用。
 * 同时出声的音轨各占一个播放头，超出缓存预算的部分只保留到重叠结束。
 */
export const POOL_LIMIT = 4;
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

interface MediaSlot {
  key: string;
  element: HTMLMediaElement;
  generation: number;
}

interface VideoSlot extends MediaSlot {
  element: HTMLVideoElement;
  used: number;
}

interface AudioSlot extends MediaSlot {
  placementId: string;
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

function silence(slot: MediaSlot) {
  slot.generation += 1;
  slot.element.muted = true;
  slot.element.pause();
}

function start(slot: MediaSlot, onBlocked?: (blocked: boolean) => void) {
  const { element } = slot;
  element.muted = false;
  if (!element.paused) return;
  const generation = ++slot.generation;
  void element.play()?.then(
    () => {
      // 旧请求兑现时，只有仍被静音的槽才应停下，不能打断新一轮播放。
      if (slot.generation !== generation && element.muted) element.pause();
    },
    (error: unknown) => {
      if (slot.generation === generation && (error as DOMException)?.name === "NotAllowedError") onBlocked?.(true);
    },
  );
}

function release(slot: MediaSlot) {
  silence(slot);
  slot.element.removeAttribute("src");
  slot.element.load();
  slot.element.remove();
}

function takeAudioSlot(pool: AudioSlot[], key: string, placementId?: string) {
  const index = pool.findIndex((slot) => slot.key === key && (placementId === undefined || slot.placementId === placementId));
  return index < 0 ? null : pool.splice(index, 1)[0];
}

function createAudioSlot(key: string, placementId: string): AudioSlot {
  const element = new Audio();
  element.preload = "auto";
  element.src = key;
  return { key, element, generation: 0, placementId };
}

/** 按起点依次取全部活动段，剩余槽位只预载临近且尚未缓冲的素材。 */
function alignAudio(
  pool: AudioSlot[],
  placements: readonly AudioPlacement[],
  audioUrl: (placement: AudioPlacement) => string | null,
  at: number,
  running: boolean,
  explicitSeek: boolean,
  rate: number,
) {
  // 旁白的 audio_path 是版本快照，BGM 上传后不再改写。项目文件 URL 已包含素材版本。
  const wanted: { placement: AudioPlacement; key: string; slot: AudioSlot | null }[] = [];
  for (const placement of placements) {
    if (placement.end <= at) continue;
    const upcoming = placement.start > at;
    if (upcoming && (wanted.length >= POOL_LIMIT || audioPreload(placement, at) === "none")) break;
    const key = audioUrl(placement);
    if (!key || (upcoming && wanted.some((item) => item.key === key))) continue;
    // 先保住仍在用的播放头，避免同源重叠段互相抢占。
    wanted.push({ placement, key, slot: takeAudioSlot(pool, key, placement.id) });
  }

  for (const slot of pool) silence(slot);
  for (const item of wanted) item.slot ??= takeAudioSlot(pool, item.key);
  // 剩下的闲槽按上次使用顺序排列。在分配新槽前先淘汰最旧的。
  const excess = Math.max(0, pool.length + wanted.length - POOL_LIMIT);
  for (const slot of pool.splice(0, excess)) release(slot);

  for (const { placement, key, slot: cached } of wanted) {
    const slot = cached ?? createAudioSlot(key, placement.id);
    slot.placementId = placement.id;
    pool.push(slot);
    const { element } = slot;
    const directive = syncAudio(placement, at, running, element, explicitSeek);
    element.volume = directive.volume;
    element.playbackRate = directive.playbackRate * rate;
    if (directive.seekTo !== null) element.currentTime = directive.seekTo;
    if (directive.play) start(slot);
    else silence(slot);
  }
}

export function usePreviewPlayer(
  media: EditTimelinePreviewMedia | null,
  urlFor: (clip: ScheduleClip) => string | null,
  audio: readonly AudioPlacement[],
  audioUrl: (placement: AudioPlacement) => string | null,
  settings?: Record<string, PreviewSettings>,
): PreviewPlayer {
  const clips = useMemo(() => previewClips(media, urlFor), [media, urlFor]);
  const duration = media ? media.schedule.duration_us / 1e6 : 0;
  const stageRef = useRef<HTMLDivElement | null>(null);
  const attachStage = useCallback((node: HTMLDivElement | null) => {
    stageRef.current = node;
  }, []);
  const pool = useRef(new Map<string, VideoSlot>());
  const audioPool = useRef<AudioSlot[]>([]);
  const clock = useRef({ t: 0, playing: false, last: 0, frame: 0 });
  const [t, setT] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [buffering, setBuffering] = useState(false);
  const [blocked, setBlocked] = useState(false);
  const clipsRef = useRef(clips);
  const audioRef = useRef(audio);
  const durationRef = useRef(duration);

  const slotFor = useCallback((clip: PreviewClip, protect: ReadonlySet<string>): VideoSlot | null => {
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
    const slot: VideoSlot = { key: clip.key, element, used: performance.now(), generation: 0 };
    pool.current.set(clip.key, slot);
    return slot;
  }, []);

  /** 把所有媒体对齐到时刻 at：当前槽可见、按需播放，下一段预载，其余槽暂停静音。 */
  const align = useCallback(
    (at: number, running: boolean, explicitSeek = false): boolean => {
      const list = clipsRef.current;
      const index = list.findIndex((clip) => at >= clip.start && at < clip.end);
      const current = index >= 0 ? list[index] : null;
      const rate = current ? settings?.[current.clipId]?.speed ?? 1 : 1;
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
        if (element.playbackRate !== rate) element.playbackRate = rate;
        const inPicture = at < current.pictureEnd;
        const target = inPicture
          ? current.sourceIn + (at - current.start)
          : current.sourceIn + Math.max(current.pictureEnd - current.start - FRAME, 0);
        element.style.opacity = String(fadeOpacity(current, at));
        const tolerance = explicitSeek ? 0 : running ? DRIFT_RESEEK : FRAME / 2;
        if (Math.abs(element.currentTime - target) > tolerance) element.currentTime = target;
        element.volume = Math.min(Math.max(current.volume * fadeOpacity(current, at), 0), 1);
        const shouldPlay = running && inPicture;
        if (shouldPlay) start(active, setBlocked);
        else silence(active);
        waiting = shouldPlay && mediaWaiting({ readyState: element.readyState, seeking: element.seeking, errored: !!element.error, ended: element.ended });
      }
      if (next && next.start - at <= PRELOAD_AHEAD) {
        const upcoming = slotFor(next, protect);
        if (upcoming && Math.abs(upcoming.element.currentTime - next.sourceIn) > FRAME && !upcoming.element.seeking) {
          upcoming.element.currentTime = next.sourceIn;
        }
      }
      alignAudio(audioPool.current, audioRef.current, audioUrl, at, running && !waiting, explicitSeek, rate);
      return waiting;
    },
    [audioUrl, slotFor, settings],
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
      const clip = clipsRef.current.find((item) => state.t >= item.start && state.t < item.end);
      const elapsed = (now - state.last) / 1000 * (clip ? settings?.[clip.clipId]?.speed ?? 1 : 1);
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
  }, [align, loop, stopLoop, settings]);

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
      align(state.t, state.playing, true);
    },
    [align],
  );

  useEffect(() => {
    clipsRef.current = clips;
    audioRef.current = [...audio].sort((a, b) => a.start - b.start);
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
    const audioKeys = new Set(audio.map(audioUrl));
    const sounds = audioPool.current;
    for (let i = sounds.length - 1; i >= 0; i--) {
      if (!audioKeys.has(sounds[i].key)) release(sounds.splice(i, 1)[0]);
    }
    align(state.t, state.playing);
  }, [align, audio, audioUrl, clips, duration]);

  useEffect(() => {
    const slots = pool.current;
    const sounds = audioPool.current;
    const state = clock.current;
    return () => {
      cancelAnimationFrame(state.frame);
      state.playing = false;
      for (const slot of slots.values()) release(slot);
      slots.clear();
      for (const slot of sounds) release(slot);
      sounds.length = 0;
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
