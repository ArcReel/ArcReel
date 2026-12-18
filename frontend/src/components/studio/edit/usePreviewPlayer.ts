import { useCallback, useEffect, useMemo, useRef, useState } from "react";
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
  start: number;
  /** 画面可播到的时刻；之后到 holdStart 之间是缺片的尾段。 */
  pictureEnd: number;
  holdStart: number;
  end: number;
  sourceIn: number;
  volume: number;
  fadeIn: number;
  fadeOut: number;
  transition: string | undefined;
  mediaDuration: number;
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
  let previousKey: string | null = null;
  return media.schedule.clips.map((clip) => {
    const start = clip.start_us / 1e6;
    const holdStart = (clip.start_us + clip.source_duration_us) / 1e6;
    const url = clip.video_path ? urlFor(clip) : null;
    const source = url ? `${clip.video_path}#${clip.content_version_id ?? clip.video_version ?? ""}` : null;
    // 同一素材连续复用时，切点两侧需要独立的播放头。
    const key = source && source === previousKey ? source + "#alternate" : source;
    previousKey = key;
    return {
      clipId: clip.clip_id,
      start,
      pictureEnd: clip.is_image ? holdStart : (clip.start_us + clip.source_duration_us - clip.missing_us) / 1e6,
      holdStart,
      end: (clip.start_us + clip.source_duration_us + clip.hold_us) / 1e6,
      sourceIn: clip.source_in_us / 1e6,
      volume: clip.volume,
      fadeIn: clip.fade_in_us / 1e6,
      fadeOut: clip.fade_out_us / 1e6,
      isImage: clip.is_image,
      transition: clip.transition_to_next?.type,
      mediaDuration: clip.media_duration_us / 1e6,
      key,
      url,
    };
  });
}

function fadeOpacity(clip: PreviewClip, t: number): number {
  let opacity = 1;
  if (clip.fadeIn > 0) opacity = Math.min(opacity, (t - clip.start) / clip.fadeIn);
  if (clip.fadeOut > 0) opacity = Math.min(opacity, (clip.end - t) / clip.fadeOut);
  return Math.min(Math.max(opacity, 0), 1);
}

interface MediaSlot {
  gain?: GainNode;
  source?: MediaElementAudioSourceNode;
  key: string;
  element: HTMLMediaElement;
  generation: number;
}

interface VideoSlot extends MediaSlot {
  element: HTMLVideoElement;
  hasFrame: boolean;
  used: number;
}

type PictureSlot = VideoSlot | { element: HTMLImageElement; key: string; used: number };

// 寻址时 readyState 会暂时回退，浏览器仍显示上一帧。槽只绑定一个素材版本，
// 首帧解码后就可一直参与合成，避免两侧交替寻址时画面在全透明和全覆盖之间跳变。
function pictureReady(slot: PictureSlot) {
  if (!("generation" in slot)) return !!slot.element.naturalWidth;
  return slot.hasFrame ||= slot.element.readyState >= 2;
}

function onPictureReady(slot: PictureSlot, paint: (() => void) | null) {
  if ("generation" in slot) {
    slot.element.onloadeddata = paint;
    slot.element.onseeked = paint;
  } else slot.element.onload = paint;
}

function releasePicture(slot: PictureSlot) {
  onPictureReady(slot, null);
  if ("generation" in slot) release(slot);
  else slot.element.remove();
}

function transitionAt(list: PreviewClip[], index: number, at: number) {
  const clip = list[index];
  if (!clip) return null;
  const left = at < clip.start + clip.fadeIn ? index - 1 : index;
  const outgoing = list[left];
  const incoming = list[left + 1];
  if (!outgoing?.transition || !incoming || at < outgoing.end - outgoing.fadeOut || at >= incoming.start + incoming.fadeIn) return null;
  const width = outgoing.fadeOut + incoming.fadeIn;
  if (!width) return null;
  const progress = Math.max(0, Math.min(1, (at - incoming.start + outgoing.fadeOut) / width));
  return { outgoing, incoming, progress };
}

function alignPicture(slot: PictureSlot, clip: PreviewClip, at: number, running: boolean, explicit: boolean, audible: boolean, blocked: (value: boolean) => void) {
  if (!("generation" in slot)) return false;
  const video = slot.element;
  pictureReady(slot); // 改写 currentTime 前记录已有的画面。
  // 与导出一致：叠化借用入点前和出点后的素材，越界或定格时延用边界帧。
  const source = clip.sourceIn + at - clip.start;
  const end = clip.sourceIn + clip.pictureEnd - clip.start;
  const limit = at >= clip.end && clip.end === clip.holdStart ? clip.mediaDuration : end;
  const moving = source >= 0 && source < limit;
  const target = moving ? source : source < 0 ? 0 : Math.max(0, limit - FRAME);
  const tolerance = explicit ? 0 : running && moving ? DRIFT_RESEEK : FRAME / 2;
  if (Math.abs(video.currentTime - target) > tolerance && (explicit || !video.seeking)) video.currentTime = target;
  video.volume = audible ? Math.min(Math.max(clip.volume * fadeOpacity(clip, at), 0), 1) : 0;
  if (!running || !moving) {
    silence(slot);
    return false;
  }
  start(slot, blocked, !audible);
  return audible && mediaWaiting({ readyState: video.readyState, seeking: video.seeking, errored: !!video.error, ended: video.ended });
}

interface AudioSlot extends MediaSlot {
  placementId: string;
}

export interface PreviewPlayer {
  t: number;
  duration: number;
  playing: boolean;
  buffering: boolean;
  flash: { white: boolean; opacity: number } | null;
  blocked: boolean;
  active: PreviewClip | null;
  clips: PreviewClip[];
  /** 挂到预览画面容器上；视频槽在其中按需创建。 */
  attachStage: (node: HTMLDivElement | null) => void;
  play: () => void;
  pause: () => void;
  toggle: () => void;
  /** 仅暂停选片时单独展示片头。时间尺和带时间码的审片链接始终预览转场。 */
  seek: (t: number, intent?: "clip") => void;
}

function silence(slot: MediaSlot) {
  slot.generation += 1;
  slot.element.muted = true;
  slot.element.pause();
}

function start(slot: MediaSlot, onBlocked?: (blocked: boolean) => void, muted = false) {
  const { element } = slot;
  element.muted = muted;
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
  slot.source?.disconnect();
  slot.gain?.disconnect();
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
  context: AudioContext | null,
  placements: readonly AudioPlacement[],
  audioUrl: (placement: AudioPlacement) => string | null,
  at: number,
  running: boolean,
  explicitSeek: boolean,
) {
  // 旁白的 audio_path 是版本快照，素材按内容版本锁定。项目文件 URL 已包含素材版本。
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
    // HTMLMediaElement.volume tops out at unity. Preserve boosts on normalized music.
    if (context?.state === "running" && placement.volume > 1 && !slot.gain) {
      slot.gain = context.createGain();
      slot.source = context.createMediaElementSource(element);
      slot.source.connect(slot.gain);
      slot.gain.connect(context.destination);
    }
    if (slot.gain) slot.gain.gain.value = directive.volume;
    element.volume = slot.gain ? 1 : Math.min(1, directive.volume);
    element.playbackRate = directive.playbackRate;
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
): PreviewPlayer {
  const clips = useMemo(() => previewClips(media, urlFor), [media, urlFor]);
  const duration = media ? media.schedule.duration_us / 1e6 : 0;
  const stageRef = useRef<HTMLDivElement | null>(null);
  const attachStage = useCallback((node: HTMLDivElement | null) => {
    stageRef.current = node;
  }, []);
  const pool = useRef(new Map<string, PictureSlot>());
  const audioPool = useRef<AudioSlot[]>([]);
  const context = useRef<AudioContext | null>(null);
  const clock = useRef({ t: 0, playing: false, inspecting: false, last: 0, frame: 0 });
  const [t, setT] = useState(0);
  const [flash, setFlash] = useState<PreviewPlayer["flash"]>(null);
  const [playing, setPlaying] = useState(false);
  const [buffering, setBuffering] = useState(false);
  const [blocked, setBlocked] = useState(false);
  const clipsRef = useRef(clips);
  const audioRef = useRef(audio);
  const durationRef = useRef(duration);

  const slotFor = useCallback((clip: PreviewClip, protect: ReadonlySet<string>): PictureSlot | null => {
    if (!clip.key || !clip.url) return null;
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
        releasePicture(victim);
        pool.current.delete(victim.key);
      }
    }
    const element = clip.isImage ? new Image() : document.createElement("video");
    element.className = "invisible absolute inset-0 size-full object-contain bg-black";
    element.src = clip.url;
    stage.prepend(element);
    if (element instanceof HTMLImageElement) {
      element.alt = "";
      element.decoding = "sync";
      const slot = { key: clip.key, element, used: performance.now() };
      pool.current.set(clip.key, slot);
      return slot;
    }
    element.playsInline = true;
    element.preload = "auto";
    element.muted = true;
    element.dataset.slotKey = clip.key;
    const slot: VideoSlot = { key: clip.key, element, used: performance.now(), generation: 0, hasFrame: false };
    element.addEventListener("loadeddata", () => { slot.hasFrame = true; }, { once: true });
    pool.current.set(clip.key, slot);
    return slot;
  }, []);

  const align = useCallback(
    (at: number, running: boolean, explicitSeek = false): boolean => {
      const list = clipsRef.current;
      const index = list.findIndex((clip) => at >= clip.start && at < clip.end);
      const current = list[index];
      const cut = clock.current.inspecting && at === current?.start ? null : transitionAt(list, index, at);
      const transition = cut?.outgoing.transition;
      setFlash(transition && transition !== "dissolve"
        ? { white: transition === "fade_white" || transition === "flash_white", opacity: 1 - fadeOpacity(current, at) }
        : null);
      const blend = cut?.outgoing.transition === "dissolve" && cut.outgoing.key && cut.incoming.key ? cut : null;
      const bottom = blend?.outgoing ?? current;
      const top = blend?.incoming;
      const next = list[index + 1];
      const protect = new Set([bottom?.key, top?.key, next?.key].filter((key): key is string => !!key));
      const base = bottom && slotFor(bottom, protect);
      const overlay = top && slotFor(top, protect);
      let waiting = false;
      for (const slot of pool.current.values()) {
        const clip = slot === base ? bottom : slot === overlay ? top : null;
        onPictureReady(slot, null);
        slot.element.classList.toggle("invisible", !clip);
        if (!clip) {
          if ("generation" in slot && !slot.element.paused) silence(slot);
          continue;
        }
        waiting = alignPicture(slot, clip, at, running, explicitSeek, clip === current, setBlocked) || waiting;
      }
      if (base) {
        base.element.style.zIndex = "0";
        base.element.style.opacity = "1";
      }
      if (overlay && blend) {
        // 源上合成：下层不透明，上层覆盖 p，实际权重分别为 1-p 和 p，不透出黑底。
        const paint = () => {
          overlay.element.style.opacity = String(!pictureReady(overlay) ? 0 : base && pictureReady(base) ? blend.progress : 1);
        };
        overlay.element.style.zIndex = "1";
        paint();
        // 播放中的下一帧会重算。暂停时等寻址或首次解码完成后再混合。
        if (!running) {
          if (base) onPictureReady(base, paint);
          onPictureReady(overlay, paint);
        }
      }
      if (next && next !== top && (!running || next.start - at <= PRELOAD_AHEAD) && next.key !== bottom?.key) {
        const upcoming = slotFor(next, protect);
        const start = Math.max(0, next.sourceIn - (current?.transition === "dissolve" ? current.fadeOut : 0));
        if (upcoming && "generation" in upcoming && Math.abs(upcoming.element.currentTime - start) > FRAME && !upcoming.element.seeking) {
          upcoming.element.currentTime = start;
        }
      }
      alignAudio(audioPool.current, context.current, audioRef.current, audioUrl, at, running && !waiting, explicitSeek);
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

  const ensureGainContext = useCallback(() => {
    if (typeof AudioContext !== "undefined" && audioRef.current.some(item => item.volume > 1)) {
      context.current ??= new AudioContext();
      if (context.current.state === "suspended") void context.current.resume().catch(() => setBlocked(true));
    }
  }, []);

  const play = useCallback(() => {
    const state = clock.current;
    if (state.playing || !clipsRef.current.length) return;
    ensureGainContext();
    if (state.t >= durationRef.current) state.t = 0;
    setBlocked(false);
    state.inspecting = false;
    state.playing = true;
    state.last = performance.now();
    setPlaying(true);
    state.frame = requestAnimationFrame(loop);
  }, [ensureGainContext, loop]);

  const pause = useCallback(() => {
    stopLoop();
    align(clock.current.t, false);
  }, [align, stopLoop]);

  const seek = useCallback(
    (to: number, intent?: "clip") => {
      const state = clock.current;
      state.inspecting = !state.playing && intent === "clip";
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
      releasePicture(slot);
      pool.current.delete(key);
    }
    const audioKeys = new Set(audio.map(audioUrl));
    const sounds = audioPool.current;
    for (let i = sounds.length - 1; i >= 0; i--) {
      if (!audioKeys.has(sounds[i].key)) release(sounds.splice(i, 1)[0]);
    }
    if (state.playing) ensureGainContext();
    align(state.t, state.playing);
  }, [align, audio, audioUrl, clips, duration, ensureGainContext]);

  useEffect(() => {
    const slots = pool.current;
    const sounds = audioPool.current;
    const state = clock.current;
    return () => {
      cancelAnimationFrame(state.frame);
      state.playing = false;
      for (const slot of slots.values()) releasePicture(slot);
      slots.clear();
      for (const slot of sounds) release(slot);
      sounds.length = 0;
      void context.current?.close();
      context.current = null;
    };
  }, []);

  const index = clips.findIndex((clip) => t >= clip.start && t < clip.end);
  const active = clips[index] ?? null;
  return {
    t,
    flash,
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
