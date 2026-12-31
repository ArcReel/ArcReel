import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { EditTimelinePreviewMedia } from "@/types/edit-timeline";
import { audioPreload, DRIFT_RESEEK, mediaWaiting, syncAudio, type AudioPlacement } from "./audio-sync";
import { readPlaybackRate, savePlaybackRate, type PlaybackRate } from "./playback-rate";
import { findClipIndex } from "./timeline-search";

/**
 * 预览只播服务端的时间安排。音视频各缓存 POOL_LIMIT 个槽，按素材版本复用。
 * 同时出声的音轨各占一个播放头，超出缓存预算的部分只保留到重叠结束。
 */
export const POOL_LIMIT = 4;
const PRELOAD_AHEAD = 2;
const IMAGE_PRELOAD_LOOKAHEAD = 3;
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

interface ImageSlot {
  element: HTMLImageElement;
  key: string;
  used: number;
  pending: boolean;
  loaded: boolean;
}

type PictureSlot = VideoSlot | ImageSlot;

function loadImage(key: string, url: string, active: boolean): ImageSlot {
  const element = new Image();
  const slot = { key, element, used: performance.now(), pending: true, loaded: false };
  element.alt = "";
  element.decoding = "async";
  element.fetchPriority = active ? "high" : "low";
  // 等加载完成再解码，避免取消预载后仍有挂起的解码请求。
  const settle = () => { slot.pending = false; };
  element.addEventListener("load", () => {
    if (!element.hasAttribute("src")) return;
    slot.loaded = true;
    if (element.decode) void element.decode().then(settle, settle);
    else settle();
  }, { once: true });
  element.addEventListener("error", settle, { once: true });
  element.src = url;
  return slot;
}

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
  else {
    if (slot.pending) slot.element.removeAttribute("src");
    slot.element.remove();
  }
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

function alignPicture(
  slot: PictureSlot,
  clip: PreviewClip,
  at: number,
  running: boolean,
  explicit: boolean,
  active: boolean,
  blocked: (value: boolean) => void,
  playbackRate: PlaybackRate,
) {
  if (!("generation" in slot)) return false;
  const video = slot.element;
  if (Math.abs(video.playbackRate - playbackRate) > 1e-3 || video.defaultPlaybackRate !== playbackRate) {
    setMediaRate(video, playbackRate);
  }
  pictureReady(slot); // 改写 currentTime 前记录已有的画面。
  // 与导出一致：叠化借用入点前和出点后的素材，越界或定格时延用边界帧。
  const source = clip.sourceIn + at - clip.start;
  const end = clip.sourceIn + clip.pictureEnd - clip.start;
  const limit = at >= clip.end && clip.end === clip.holdStart ? clip.mediaDuration : end;
  const moving = source >= 0 && source < limit;
  const target = moving ? source : source < 0 ? 0 : Math.max(0, limit - FRAME);
  const tolerance = explicit ? 0 : running && moving ? DRIFT_RESEEK * playbackRate : FRAME / 2;
  if (Math.abs(video.currentTime - target) > tolerance && (explicit || !video.seeking)) video.currentTime = target;
  video.volume = active ? Math.min(Math.max(clip.volume * fadeOpacity(clip, at), 0), 1) : 0;
  if (!running || !moving) {
    silence(slot);
    return false;
  }
  start(slot, blocked, !active);
  return active && mediaWaiting({ readyState: video.readyState, seeking: video.seeking, errored: !!video.error, ended: video.ended });
}

interface AudioSlot extends MediaSlot {
  placementId: string;
}

export interface PreviewFlash {
  white: boolean;
  opacity: number;
}

export interface PreviewPlayer {
  /** 当前播放时刻（秒）；直读 ref，不触发 React 重渲染。高频 UI 请订阅 subscribeTime。 */
  readonly t: number;
  getTime: () => number;
  subscribeTime: (listener: (t: number) => void) => () => void;
  duration: number;
  playing: boolean;
  playbackRate: PlaybackRate;
  setPlaybackRate: (rate: PlaybackRate) => void;
  buffering: boolean;
  /** 当前闪白/黑场转场遮罩；直读 ref，高频 UI 请订阅 subscribeTime + getFlash。 */
  readonly flash: PreviewFlash | null;
  getFlash: () => PreviewFlash | null;
  blocked: boolean;
  /** 当前时刻对应的片段；直读 ref，高频 UI 请订阅 subscribeTime + getActiveClip。 */
  readonly active: PreviewClip | null;
  getActiveClip: () => PreviewClip | null;
  /** 当前片段已有可显示的画面，预载槽就绪不计入。 */
  getFrameReady: () => boolean;
  clips: PreviewClip[];
  /** 挂到预览画面容器上；视频槽在其中按需创建。 */
  attachStage: (node: HTMLDivElement | null) => void;
  play: () => void;
  pause: () => void;
  toggle: () => void;
  /** 仅暂停选片时单独展示片头。时间尺和带时间码的审片链接始终预览转场。 */
  seek: (t: number, intent?: "clip") => void;
}

function setMediaRate(element: HTMLMediaElement, rate: PlaybackRate) {
  element.defaultPlaybackRate = rate;
  element.playbackRate = rate;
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

function createAudioSlot(key: string, placementId: string, playbackRate: PlaybackRate): AudioSlot {
  const element = new Audio();
  element.preload = "auto";
  element.src = key;
  setMediaRate(element, playbackRate);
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
  playbackRate: PlaybackRate,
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
    const slot = cached ?? createAudioSlot(key, placement.id, playbackRate);
    slot.placementId = placement.id;
    pool.push(slot);
    const { element } = slot;
    const directive = syncAudio(placement, at, running, element, explicitSeek, playbackRate);
    // HTMLMediaElement.volume tops out at unity. Preserve boosts on normalized music.
    if (context?.state === "running" && placement.volume > 1 && !slot.gain) {
      slot.gain = context.createGain();
      slot.source = context.createMediaElementSource(element);
      slot.source.connect(slot.gain);
      slot.gain.connect(context.destination);
    }
    if (slot.gain) slot.gain.gain.value = directive.volume;
    element.volume = slot.gain ? 1 : Math.min(1, directive.volume);
    const rate = playbackRate * (1 + directive.rateNudge);
    if (Math.abs(element.playbackRate - rate) > 1e-3) element.playbackRate = rate;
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
  const imagePreloadPool = useRef(new Map<string, ImageSlot>());
  const preloadedWindowRef = useRef<{ clips: readonly PreviewClip[] | null; baseIndex: number }>({
    clips: null,
    baseIndex: -1,
  });
  const audioPool = useRef<AudioSlot[]>([]);
  const context = useRef<AudioContext | null>(null);
  const [playbackRate, setRate] = useState(readPlaybackRate);
  const clock = useRef({ playbackRate, t: 0, playing: false, inspecting: false, last: 0, frame: 0 });
  const flashRef = useRef<PreviewFlash | null>(null);
  const initialActiveIndex = findClipIndex(clips, 0);
  const activeIndexRef = useRef(initialActiveIndex);
  const activeClipRef = useRef<PreviewClip | null>(initialActiveIndex >= 0 ? clips[initialActiveIndex] : null);
  const paintedClip = useRef<PreviewClip | null>(null);
  const listenersRef = useRef(new Set<(t: number) => void>());

  const [playing, setPlaying] = useState(false);
  const [buffering, setBuffering] = useState(false);
  const [blocked, setBlocked] = useState(false);
  const bufferingRef = useRef(false);
  const blockedRef = useRef(false);

  const clipsRef = useRef(clips);
  const audioRef = useRef(audio);
  const durationRef = useRef(duration);

  const setPlaybackRate = useCallback((rate: PlaybackRate) => {
    clock.current.playbackRate = rate;
    for (const slot of pool.current.values()) {
      if ("generation" in slot) setMediaRate(slot.element, rate);
    }
    for (const slot of audioPool.current) setMediaRate(slot.element, rate);
    setRate(rate);
    savePlaybackRate(rate);
  }, []);

  const updateBuffering = useCallback((next: boolean) => {
    if (bufferingRef.current === next) return;
    bufferingRef.current = next;
    setBuffering(next);
  }, []);

  const updateBlocked = useCallback((next: boolean) => {
    if (blockedRef.current === next) return;
    blockedRef.current = next;
    setBlocked(next);
  }, []);

  const getTime = useCallback(() => clock.current.t, []);
  const getFlash = useCallback(() => flashRef.current, []);
  const getActiveClip = useCallback(() => activeClipRef.current, []);
  const getFrameReady = useCallback(() => !!paintedClip.current && paintedClip.current === activeClipRef.current, []);

  const subscribeTime = useCallback((listener: (t: number) => void) => {
    listenersRef.current.add(listener);
    return () => {
      listenersRef.current.delete(listener);
    };
  }, []);

  const notifyTime = useCallback((at: number) => {
    for (const listener of listenersRef.current) listener(at);
  }, []);

  const preloadLookaheadImages = useCallback((list: readonly PreviewClip[], index: number) => {
    const baseIndex = index >= 0 ? index : 0;
    const prev = preloadedWindowRef.current;
    if (prev.clips === list && prev.baseIndex === baseIndex) return;
    preloadedWindowRef.current = { clips: list, baseIndex };

    const preloadMap = imagePreloadPool.current;
    const end = Math.min(list.length - 1, baseIndex + IMAGE_PRELOAD_LOOKAHEAD);
    const wanted = new Map<string, string>();
    for (let i = baseIndex; i <= end; i++) {
      const item = list[i];
      if (item.isImage && item.key && item.url) wanted.set(item.key, item.url);
    }
    for (const [key, slot] of preloadMap) {
      if (wanted.has(key)) continue;
      releasePicture(slot);
      preloadMap.delete(key);
    }
    // 当前片段排在窗口首位，已预载的图片直接提到高优先级。
    for (const [key, url] of wanted) {
      const active = key === list[index]?.key;
      const slot = pool.current.get(key) ?? preloadMap.get(key);
      if (!slot) preloadMap.set(key, loadImage(key, url, active));
      else if (active && !("generation" in slot)) slot.element.fetchPriority = "high";
    }
  }, []);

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
    const className = "invisible absolute inset-0 size-full object-contain bg-black";
    if (clip.isImage) {
      const slot = imagePreloadPool.current.get(clip.key) ?? loadImage(clip.key, clip.url, true);
      imagePreloadPool.current.delete(clip.key);
      slot.used = performance.now();
      slot.element.className = className;
      stage.prepend(slot.element);
      pool.current.set(clip.key, slot);
      return slot;
    }
    const element = document.createElement("video");
    element.className = className;
    element.src = clip.url;
    setMediaRate(element, clock.current.playbackRate);
    stage.prepend(element);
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
      const index = findClipIndex(list, at, activeIndexRef.current);
      activeIndexRef.current = index;
      const current = index >= 0 ? list[index] : undefined;
      activeClipRef.current = current ?? null;
      preloadLookaheadImages(list, index);

      const cut = clock.current.inspecting && at === current?.start ? null : transitionAt(list, index, at);
      const transition = cut?.outgoing.transition;
      flashRef.current = transition && transition !== "dissolve" && current
        ? { white: transition === "fade_white" || transition === "flash_white", opacity: 1 - fadeOpacity(current, at) }
        : null;
      const blend = cut?.outgoing.transition === "dissolve" && cut.outgoing.key && cut.incoming.key ? cut : null;
      const bottom = blend?.outgoing ?? current;
      const top = blend?.incoming;
      const next = index >= 0 ? list[index + 1] : undefined;
      const protect = new Set([bottom?.key, top?.key, next?.key].filter((key): key is string => !!key));
      const base = bottom && slotFor(bottom, protect);
      const overlay = top && slotFor(top, protect);
      // 先判断当前图片是否就绪，让叠化另一侧的视频也停在同一帧。
      const active = current === top ? overlay : base;
      const imageWaiting = !!(running && active && "pending" in active && active.pending);
      let waiting = imageWaiting;
      for (const slot of pool.current.values()) {
        const clip = slot === base ? bottom : slot === overlay ? top : null;
        onPictureReady(slot, null);
        slot.element.classList.toggle("invisible", !clip);
        if (!clip) {
          if ("generation" in slot && !slot.element.paused) silence(slot);
          if (!("generation" in slot) && slot.pending && !protect.has(slot.key)) {
            releasePicture(slot);
            pool.current.delete(slot.key);
          }
          continue;
        }
        waiting = alignPicture(
          slot,
          clip,
          at,
          running && !imageWaiting,
          explicitSeek,
          clip === current,
          updateBlocked,
          clock.current.playbackRate,
        ) || waiting;
      }
      if (base) {
        base.element.style.zIndex = "0";
        base.element.style.opacity = "1";
      }
      const paint = () => {
        const baseReady = base && pictureReady(base);
        const overlayReady = overlay && pictureReady(overlay);
        // naturalWidth 在图片下载中就可能非零，等 load 后再揭开移动端占位。
        const baseVisible = base && ("loaded" in base ? base.loaded : baseReady);
        const overlayVisible = overlay && ("loaded" in overlay ? overlay.loaded : overlayReady);
        base?.element.classList.toggle("max-md:invisible", !baseVisible);
        overlay?.element.classList.toggle("max-md:invisible", !overlayVisible);
        paintedClip.current = current && (current === top ? overlayVisible : baseVisible) ? current : null;
        if (overlay && blend) {
          // 源上合成：下层不透明，上层覆盖 p，实际权重分别为 1-p 和 p，不透出黑底。
          overlay.element.style.zIndex = "1";
          overlay.element.style.opacity = String(!overlayReady ? 0 : baseReady ? blend.progress : 1);
        }
      };
      paint();
      // 播放时下一帧会重算。暂停时首帧解码也要更新字幕，不必等到下次寻址。
      if (!running && (blend || !paintedClip.current)) {
        const repaint = () => {
          paint();
          notifyTime(at);
        };
        if (base) onPictureReady(base, repaint);
        if (overlay) onPictureReady(overlay, repaint);
      }
      if (next && next !== top && (!running || next.start - at <= PRELOAD_AHEAD) && next.key !== bottom?.key) {
        const upcoming = slotFor(next, protect);
        const start = Math.max(0, next.sourceIn - (current?.transition === "dissolve" ? current.fadeOut : 0));
        if (upcoming && "generation" in upcoming && Math.abs(upcoming.element.currentTime - start) > FRAME && !upcoming.element.seeking) {
          upcoming.element.currentTime = start;
        }
      }
      alignAudio(audioPool.current, context.current, audioRef.current, audioUrl, at, running && !waiting, explicitSeek, clock.current.playbackRate);
      return waiting;
    },
    [audioUrl, notifyTime, preloadLookaheadImages, slotFor, updateBlocked],
  );

  const stopLoop = useCallback(() => {
    cancelAnimationFrame(clock.current.frame);
    clock.current.frame = 0;
    clock.current.playing = false;
    setPlaying(false);
    updateBuffering(false);
  }, [updateBuffering]);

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
      updateBuffering(waiting);
      if (!waiting) {
        state.t = Math.min(state.t + elapsed * state.playbackRate, durationRef.current);
        const list = clipsRef.current;
        const nextIdx = findClipIndex(list, state.t, activeIndexRef.current);
        activeIndexRef.current = nextIdx;
        activeClipRef.current = nextIdx >= 0 ? list[nextIdx] : null;
      }
      if (state.t >= durationRef.current) {
        stopLoop();
        align(state.t, false);
        notifyTime(state.t);
        return;
      }
      notifyTime(state.t);
      state.frame = requestAnimationFrame(loop);
    };
  }, [align, loop, notifyTime, stopLoop, updateBuffering]);

  const ensureGainContext = useCallback(() => {
    if (typeof AudioContext !== "undefined" && audioRef.current.some(item => item.volume > 1)) {
      context.current ??= new AudioContext();
      if (context.current.state === "suspended") void context.current.resume().catch(() => updateBlocked(true));
    }
  }, [updateBlocked]);

  const play = useCallback(() => {
    const state = clock.current;
    if (state.playing || !clipsRef.current.length) return;
    ensureGainContext();
    if (state.t >= durationRef.current) {
      state.t = 0;
      const list = clipsRef.current;
      const idx = findClipIndex(list, 0);
      activeIndexRef.current = idx;
      activeClipRef.current = idx >= 0 ? list[idx] : null;
      notifyTime(0);
    }
    updateBlocked(false);
    state.inspecting = false;
    state.playing = true;
    state.last = performance.now();
    setPlaying(true);
    state.frame = requestAnimationFrame(loop);
  }, [ensureGainContext, loop, notifyTime, updateBlocked]);

  const pause = useCallback(() => {
    stopLoop();
    align(clock.current.t, false);
    notifyTime(clock.current.t);
  }, [align, notifyTime, stopLoop]);

  const toggle = useCallback(() => {
    if (clock.current.playing) pause();
    else play();
  }, [pause, play]);

  const seek = useCallback(
    (to: number, intent?: "clip") => {
      const state = clock.current;
      state.inspecting = !state.playing && intent === "clip";
      state.t = Math.min(Math.max(to, 0), durationRef.current);
      state.last = performance.now();
      align(state.t, state.playing, true);
      notifyTime(state.t);
    },
    [align, notifyTime],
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
    notifyTime(state.t);
  }, [align, audio, audioUrl, clips, duration, ensureGainContext, notifyTime]);

  useEffect(() => {
    const slots = pool.current;
    const preloads = imagePreloadPool.current;
    const sounds = audioPool.current;
    const state = clock.current;
    const listeners = listenersRef.current;
    return () => {
      cancelAnimationFrame(state.frame);
      state.frame = 0;
      state.playing = false;
      for (const slot of slots.values()) releasePicture(slot);
      slots.clear();
      for (const slot of preloads.values()) releasePicture(slot);
      preloads.clear();
      preloadedWindowRef.current = { clips: null, baseIndex: -1 };
      for (const slot of sounds) release(slot);
      sounds.length = 0;
      listeners.clear();
      void context.current?.close();
      context.current = null;
    };
  }, []);

  return useMemo<PreviewPlayer>(
    () => ({
      get t() {
        return getTime();
      },
      getTime,
      subscribeTime,
      get flash() {
        return getFlash();
      },
      getFlash,
      duration,
      playbackRate,
      setPlaybackRate,
      playing,
      buffering,
      blocked,
      get active() {
        return getActiveClip();
      },
      getActiveClip,
      getFrameReady,
      clips,
      attachStage,
      play,
      pause,
      toggle,
      seek,
    }),
    [
      attachStage,
      blocked,
      buffering,
      clips,
      duration,
      getActiveClip,
      getFrameReady,
      getFlash,
      getTime,
      pause,
      play,
      playbackRate,
      setPlaybackRate,
      playing,
      seek,
      subscribeTime,
      toggle,
    ],
  );
}
