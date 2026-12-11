import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Download, Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { Toggle } from "@/components/ui/toggle";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import type {
  PresentationReadModel,
  PresentationResourceType,
  PresentationVariant,
} from "@/types/generation/presentation";
import { errMsg } from "@/utils/async";
import { downloadBlob } from "@/utils/download";
import { useItemPositionLabel } from "@/components/shared/episode-item/useEpisodeItem";

interface PresentationPlayerProps {
  projectName: string;
  resourceType: PresentationResourceType;
  resourceId: string;
  videoVersion?: number;
  audioVersion?: number;
  posterPath?: string | null;
  initialVariant?: PresentationVariant;
  startAt?: { seconds: number; requestId: string };
  onStartApplied?: (requestId: string) => void;
  className?: string;
}

const START_END_MARGIN_SECONDS = 0.05;
const REPLAY_END_TOLERANCE_SECONDS = 0.001;

function getEffectiveEndSeconds(presentationEnd: number, mediaDuration: number): number {
  return Number.isFinite(mediaDuration) && mediaDuration > 0
    ? Math.min(presentationEnd, mediaDuration)
    : presentationEnd;
}

function isExpectedMediaPlayRejection(err: unknown): boolean {
  const name =
    err instanceof Error
      ? err.name
      : typeof err === "object" && err !== null && "name" in err
        ? String(err.name)
        : "";
  return name === "NotAllowedError" || name === "AbortError";
}

interface PresentationLoadState {
  resourceKey: string;
  requestKey: string;
  presentation: PresentationReadModel | null;
  error: string | null;
  supportsVariants: boolean;
}

export function PresentationPlayer({
  projectName,
  resourceType,
  resourceId,
  videoVersion,
  audioVersion,
  posterPath,
  initialVariant = "post_production",
  startAt,
  onStartApplied,
  className = "",
}: PresentationPlayerProps) {
  const { t } = useTranslation("dashboard");
  const itemLabel = useItemPositionLabel(resourceId);
  const videoRef = useRef<HTMLVideoElement>(null);
  const audioRef = useRef<HTMLAudioElement>(null);
  const retainedVideoRef = useRef<HTMLVideoElement>(null);
  const retainedAudioRef = useRef<HTMLAudioElement>(null);
  const requestEpochRef = useRef(0);
  const [variant, setVariant] = useState<PresentationVariant>(initialVariant);
  const [loadState, setLoadState] = useState<PresentationLoadState>({
    resourceKey: "",
    requestKey: "",
    presentation: null,
    error: null,
    supportsVariants: false,
  });
  const [downloading, setDownloading] = useState(false);
  const [positionMicroseconds, setPositionMicroseconds] = useState(0);
  const [nativeCaptionsShowing, setNativeCaptionsShowing] = useState(false);
  const fullscreenAutoTrackRef = useRef<TextTrack | null>(null);
  const togglingAutoTrackRef = useRef(false);
  const loggedNarrationErrorSrcRef = useRef<string | null>(null);
  const loggedVideoPlayErrorSrcRef = useRef<string | null>(null);
  const canonicalPath =
    resourceType === "videos"
      ? `videos/scene_${resourceId}.mp4`
      : `reference_videos/${resourceId}.mp4`;
  const fingerprint = useProjectsStore((state) => state.getAssetFingerprint(canonicalPath));
  const narrationFingerprint = useProjectsStore((state) =>
    state.getAssetFingerprint(`audio/segment_${resourceId}.wav`),
  );
  const projectSnapshotRevision = useProjectsStore(
    (state) => state.projectSnapshotRevisions[projectName] ?? 0,
  );
  const posterFingerprint = useProjectsStore((state) =>
    posterPath ? state.getAssetFingerprint(posterPath) : null,
  );
  const resourceKey = JSON.stringify([projectName, resourceType, resourceId, videoVersion, audioVersion]);
  const requestKey = JSON.stringify([
    projectName,
    resourceType,
    resourceId,
    variant,
    videoVersion,
    audioVersion,
    fingerprint,
    narrationFingerprint,
    projectSnapshotRevision,
  ]);
  const requestMatches = loadState.requestKey === requestKey;
  const presentation = requestMatches ? loadState.presentation : null;
  const error = requestMatches ? loadState.error : null;
  const loading = !requestMatches;

  const bindVideo = useCallback((video: HTMLVideoElement | null) => {
    videoRef.current = video;
    if (video) retainedVideoRef.current = video;
  }, []);

  const bindNarration = useCallback((audio: HTMLAudioElement | null) => {
    audioRef.current = audio;
    if (audio) retainedAudioRef.current = audio;
  }, []);

  const stopRetainedMedia = useCallback(() => {
    retainedVideoRef.current?.pause();
    retainedAudioRef.current?.pause();
    retainedVideoRef.current = null;
    retainedAudioRef.current = null;
  }, []);

  useEffect(() => {
    const epoch = ++requestEpochRef.current;
    const controller = new AbortController();
    void API.getPresentation(projectName, resourceType, resourceId, {
      variant,
      videoVersion,
      audioVersion,
      signal: controller.signal,
    })
      .then((value) => {
        if (requestEpochRef.current !== epoch) return;
        setLoadState({
          resourceKey,
          requestKey,
          presentation: value,
          error: null,
          supportsVariants: value.speech_mode === "narrator_voiceover",
        });
        setPositionMicroseconds(0);
      })
      .catch((cause: unknown) => {
        if (
          requestEpochRef.current !== epoch ||
          (cause instanceof DOMException && cause.name === "AbortError")
        ) {
          return;
        }
        setLoadState((previous) => ({
          resourceKey,
          requestKey,
          presentation: null,
          error: errMsg(cause),
          supportsVariants: previous.resourceKey === resourceKey && previous.supportsVariants,
        }));
      });
    return () => {
      controller.abort();
      stopRetainedMedia();
      if (requestEpochRef.current === epoch) requestEpochRef.current += 1;
    };
  }, [
    projectName,
    resourceType,
    resourceId,
    variant,
    videoVersion,
    audioVersion,
    fingerprint,
    narrationFingerprint,
    projectSnapshotRevision,
    resourceKey,
    requestKey,
    stopRetainedMedia,
  ]);

  const enforceVideoAudioPolicy = useCallback(
    (video: HTMLVideoElement) => {
      if (!presentation) return;
      if (!presentation.video.audio_enabled || presentation.video.gain === 0) {
        if (!video.muted) video.muted = true;
      }
    },
    [presentation],
  );

  const synchronizeNarrationControls = useCallback(
    (video: HTMLVideoElement) => {
      const audio = audioRef.current;
      const narration = presentation?.narration_audio;
      if (!audio || !narration || !presentation) return;
      audio.volume = Math.min(1, video.volume * narration.gain);
      audio.muted = presentation.video.audio_enabled && presentation.video.gain > 0 ? video.muted : false;
      audio.playbackRate = video.playbackRate;
    },
    [presentation],
  );

  useEffect(() => {
    if (videoRef.current && presentation) {
      videoRef.current.volume = presentation.narration_audio?.gain ?? presentation.video.gain;
      videoRef.current.muted = !presentation.video.audio_enabled || presentation.video.gain === 0;
      enforceVideoAudioPolicy(videoRef.current);
      synchronizeNarrationControls(videoRef.current);
    }
  }, [enforceVideoAudioPolicy, presentation, synchronizeNarrationControls]);

  const synchronizeNarration = useCallback(
    (play: boolean) => {
      const video = videoRef.current;
      const audio = audioRef.current;
      const narration = presentation?.narration_audio;
      if (!video || !audio || !narration) return;
      synchronizeNarrationControls(video);
      const start = narration.start_microseconds / 1_000_000;
      const duration = narration.duration_microseconds / 1_000_000;
      const audioTime = video.currentTime - start;
      if (audioTime < 0 || audioTime >= duration) {
        audio.pause();
        return;
      }
      if (Math.abs(audio.currentTime - audioTime) > 0.1) audio.currentTime = audioTime;
      if (play) {
        void audio.play().catch((err: unknown) => {
          if (isExpectedMediaPlayRejection(err)) return;
          const srcKey = `${narration.artifact_path}:${narration.content_digest}`;
          if (loggedNarrationErrorSrcRef.current !== srcKey) {
            loggedNarrationErrorSrcRef.current = srcKey;
            console.warn("[presentation-player] narration audio play failed", err);
          }
        });
      }
    },
    [presentation, synchronizeNarrationControls],
  );

  const presentationBounds = useMemo(() => {
    if (!presentation) return null;
    const start = presentation.video.start_microseconds / 1_000_000;
    return {
      start,
      end: start + presentation.video.duration_microseconds / 1_000_000,
      durationMicroseconds: presentation.video.duration_microseconds,
    };
  }, [presentation]);

  const appliedStartRef = useRef<string | null>(null);
  useEffect(() => {
    const video = videoRef.current;
    if (!startAt || !presentationBounds || !video || appliedStartRef.current === startAt.requestId) return;
    const apply = () => {
      const end = getEffectiveEndSeconds(presentationBounds.end, video.duration);
      const target = Math.max(
        presentationBounds.start,
        Math.min(startAt.seconds, end - START_END_MARGIN_SECONDS),
      );
      appliedStartRef.current = startAt.requestId;
      video.currentTime = target;
      video.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
      void video.play().catch((err: unknown) => {
        if (isExpectedMediaPlayRejection(err)) return;
        const srcKey = video.currentSrc || video.src || "video";
        if (loggedVideoPlayErrorSrcRef.current !== srcKey) {
          loggedVideoPlayErrorSrcRef.current = srcKey;
          console.warn("[presentation-player] video autoplay failed", err);
        }
      });
      onStartApplied?.(startAt.requestId);
    };
    if (video.readyState >= HTMLMediaElement.HAVE_METADATA) {
      apply();
      return;
    }
    video.addEventListener("loadedmetadata", apply, { once: true });
    return () => video.removeEventListener("loadedmetadata", apply);
  }, [startAt, presentationBounds, onStartApplied]);

  const stopAtPresentationBoundary = useCallback(
    (video: HTMLVideoElement) => {
      if (!presentationBounds) return false;
      const endSeconds = getEffectiveEndSeconds(presentationBounds.end, video.duration);
      if (video.currentTime < endSeconds) return false;
      if (video.currentTime !== endSeconds) video.currentTime = endSeconds;
      video.pause();
      audioRef.current?.pause();
      setPositionMicroseconds(presentationBounds.durationMicroseconds);
      return true;
    },
    [presentationBounds],
  );

  const seekToStartForPlayback = useCallback(
    (video: HTMLVideoElement) => {
      if (!presentationBounds) return false;
      const endSeconds = getEffectiveEndSeconds(presentationBounds.end, video.duration);
      const beforeStart = video.currentTime < presentationBounds.start;
      const atReplayBoundary =
        video.currentTime > presentationBounds.start && video.currentTime >= endSeconds - REPLAY_END_TOLERANCE_SECONDS;
      if (!beforeStart && !atReplayBoundary) return false;
      video.currentTime = presentationBounds.start;
      return true;
    },
    [presentationBounds],
  );

  const refreshNativeCaptionMode = useCallback(() => {
    const tracks = videoRef.current?.textTracks;
    let showing = false;
    if (tracks) {
      for (let index = 0; index < tracks.length; index += 1) {
        if (tracks[index]?.mode === "showing") {
          showing = true;
          break;
        }
      }
    }
    if (!togglingAutoTrackRef.current && fullscreenAutoTrackRef.current && !showing) {
      fullscreenAutoTrackRef.current = null;
    }
    setNativeCaptionsShowing(showing);
  }, []);

  useEffect(() => {
    const tracks = videoRef.current?.textTracks;
    refreshNativeCaptionMode();
    tracks?.addEventListener?.("change", refreshNativeCaptionMode);
    return () => tracks?.removeEventListener?.("change", refreshNativeCaptionMode);
  }, [presentation, refreshNativeCaptionMode]);

  useEffect(() => {
    const video = videoRef.current;
    if (!video || !presentation?.subtitles_webvtt) return;
    const syncFullscreenCaptions = () => {
      const inVideoFullscreen =
        document.fullscreenElement === video ||
        (video as HTMLVideoElement & { webkitDisplayingFullscreen?: boolean }).webkitDisplayingFullscreen === true;
      const tracks = video.textTracks;
      if (!tracks) return;
      if (inVideoFullscreen) {
        let anyShowing = false;
        let firstCaptions: TextTrack | null = null;
        for (let index = 0; index < tracks.length; index += 1) {
          const track = tracks[index];
          if (!track) continue;
          if (track.mode === "showing") anyShowing = true;
          if (!firstCaptions && track.kind === "captions") firstCaptions = track;
        }
        if (!anyShowing && firstCaptions) {
          togglingAutoTrackRef.current = true;
          firstCaptions.mode = "showing";
          fullscreenAutoTrackRef.current = firstCaptions;
          togglingAutoTrackRef.current = false;
          refreshNativeCaptionMode();
        }
      } else if (fullscreenAutoTrackRef.current) {
        const autoTrack = fullscreenAutoTrackRef.current;
        fullscreenAutoTrackRef.current = null;
        togglingAutoTrackRef.current = true;
        if (autoTrack.mode === "showing") autoTrack.mode = "disabled";
        togglingAutoTrackRef.current = false;
        refreshNativeCaptionMode();
      }
    };
    document.addEventListener("fullscreenchange", syncFullscreenCaptions);
    video.addEventListener("webkitbeginfullscreen", syncFullscreenCaptions);
    video.addEventListener("webkitendfullscreen", syncFullscreenCaptions);
    return () => {
      document.removeEventListener("fullscreenchange", syncFullscreenCaptions);
      video.removeEventListener("webkitbeginfullscreen", syncFullscreenCaptions);
      video.removeEventListener("webkitendfullscreen", syncFullscreenCaptions);
      fullscreenAutoTrackRef.current = null;
    };
  }, [presentation, refreshNativeCaptionMode]);

  const videoUrl = presentation
    ? API.getFileUrl(projectName, presentation.video.artifact_path, presentation.video.content_digest)
    : null;
  const narrationUrl = presentation?.narration_audio
    ? API.getFileUrl(
        projectName,
        presentation.narration_audio.artifact_path,
        presentation.narration_audio.content_digest,
      )
    : null;
  const posterUrl = posterPath
    ? API.getFileUrl(projectName, posterPath, posterFingerprint)
    : undefined;
  const captions = useMemo(
    () =>
      presentation?.subtitles_webvtt
        ? `data:text/vtt;charset=utf-8,${encodeURIComponent(presentation.subtitles_webvtt)}`
        : undefined,
    [presentation],
  );
  const activeCue = presentation?.subtitles.find(
    (cue) =>
      cue.start_microseconds <= positionMicroseconds &&
      positionMicroseconds < cue.start_microseconds + cue.duration_microseconds,
  );

  function syncPlaybackPosition(video: HTMLVideoElement) {
    if (stopAtPresentationBoundary(video)) return;
    setPositionMicroseconds(Math.round(video.currentTime * 1_000_000));
    synchronizeNarration(!video.paused);
  }

  const chooseVariant = (next: PresentationVariant) => {
    if (next === variant) return;
    setVariant(next);
  };

  const downloadBundle = async () => {
    if (!presentation || downloading) return;
    setDownloading(true);
    try {
      const { blob, filename } = await API.downloadPresentationBundle(
        projectName,
        resourceType,
        resourceId,
        {
          variant: presentation.variant,
          videoVersion: presentation.video.version,
          audioVersion: presentation.narration_audio?.version,
        },
      );
      downloadBlob(blob, filename);
    } catch (cause) {
      useAppStore
        .getState()
        .pushToast(t("presentation_download_failed", { message: errMsg(cause) }), "error");
    } finally {
      // react-doctor-disable-next-line react-doctor/no-unowned-async-error-clear -- 下载在途时按钮禁用且入口先判 downloading，不会有更新的下载同时持有这个标志
      setDownloading(false);
    }
  };

  if (loading && !presentation) {
    return (
      <div className={`dark grid h-full w-full place-items-center bg-black/35 ${className}`}>
        <Loader2 className="h-5 w-5 animate-spin text-white/60" aria-label={t("presentation_loading")} />
      </div>
    );
  }

  if (!presentation || !videoUrl) {
    return (
      <div
        className={`dark flex h-full w-full flex-col items-center justify-center gap-2 bg-black/40 p-4 text-center ${className}`}
      >
        <p role="alert" className="text-xs text-warn">
          {error || t("presentation_unavailable")}
        </p>
        {loadState.supportsVariants && (
          <VariantControls
            variant={variant}
            postProductionLabel={t("presentation_post_production")}
            useTtsLabel={t("presentation_use_tts")}
            onChoose={chooseVariant}
          />
        )}
      </div>
    );
  }

  return (
    <div className={`dark @container/player relative h-full w-full bg-black ${className}`}>
      <video
        ref={bindVideo}
        src={videoUrl}
        poster={posterUrl}
        aria-label={t("presentation_video_aria", { id: itemLabel })}
        controls
        playsInline
        preload="metadata"
        muted={!presentation.video.audio_enabled || presentation.video.gain === 0}
        onVolumeChange={(event) => {
          enforceVideoAudioPolicy(event.currentTarget);
          synchronizeNarrationControls(event.currentTarget);
        }}
        onRateChange={(event) => synchronizeNarrationControls(event.currentTarget)}
        onPlay={(event) => {
          if (seekToStartForPlayback(event.currentTarget)) return;
          if (!stopAtPresentationBoundary(event.currentTarget)) synchronizeNarration(true);
        }}
        onPlaying={(event) => {
          if (!stopAtPresentationBoundary(event.currentTarget)) synchronizeNarration(true);
        }}
        onPause={() => audioRef.current?.pause()}
        onWaiting={() => audioRef.current?.pause()}
        onStalled={() => audioRef.current?.pause()}
        onSeeked={(event) => syncPlaybackPosition(event.currentTarget)}
        onTimeUpdate={(event) => syncPlaybackPosition(event.currentTarget)}
        onEnded={() => audioRef.current?.pause()}
        className="h-full w-full object-contain"
      >
        <track kind="captions" src={captions} srcLang="und" label={t("presentation_captions")} />
      </video>
      {narrationUrl && (
        <audio
          ref={bindNarration}
          src={narrationUrl}
          aria-label={t("presentation_tts_track_aria", { id: itemLabel })}
          preload="metadata"
          className="hidden"
        >
          <track kind="captions" src={captions} srcLang="und" label={t("presentation_captions")} />
        </audio>
      )}

      {activeCue && !nativeCaptionsShowing && (
        <div
          data-testid="presentation-subtitle-overlay"
          className="pointer-events-none absolute inset-x-2 top-9 bottom-18 flex items-end justify-center @min-[480px]/player:inset-x-4 @min-[480px]/player:top-10 @min-[480px]/player:bottom-20"
        >
          <span className="max-h-full max-w-[92%] overflow-hidden rounded-md bg-black/75 px-2.5 py-0.5 text-center text-xs leading-snug whitespace-pre-line text-white shadow-lg wrap-break-word @min-[480px]/player:py-1 @min-[480px]/player:text-sm">
            {activeCue.text}
          </span>
        </div>
      )}

      <div className="absolute inset-x-2 top-1 flex items-center gap-1 overflow-x-auto whitespace-nowrap *:shrink-0 @max-[480px]/player:scroll-fade-x @min-[480px]/player:top-2 @min-[480px]/player:flex-wrap @min-[480px]/player:gap-1.5 @min-[480px]/player:overflow-visible">
        <span className="rounded-sm bg-black/70 px-1.5 py-0.5 text-xs font-medium text-white/85">
          {t(`presentation_selection_${presentation.selection}`)}
        </span>
        {presentation.currency && (
          <span
            className={`rounded-sm bg-black/70 px-1.5 py-0.5 text-xs font-medium ${
              presentation.currency === "current" ? "text-good" : "text-warn"
            }`}
          >
            {t(`presentation_currency_${presentation.currency}`)}
          </span>
        )}
        {presentation.timing === "mechanical" && (
          <span className="rounded-sm bg-black/70 px-1.5 py-0.5 text-xs text-white/70">
            {t("presentation_mechanical_timing")}
          </span>
        )}
        <span className="flex-1" />
        {presentation.speech_mode === "narrator_voiceover" && (
          <VariantControls
            variant={variant}
            postProductionLabel={t("presentation_post_production")}
            useTtsLabel={t("presentation_use_tts")}
            onChoose={chooseVariant}
          />
        )}
        <Button
          variant="secondary"
          size="icon-xs"
          onClick={() => void downloadBundle()}
          disabled={downloading}
          aria-label={t("presentation_download")}
        >
          {downloading ? <Loader2 className="animate-spin" aria-hidden /> : <Download aria-hidden />}
        </Button>
      </div>
    </div>
  );
}

function VariantControls({
  variant,
  postProductionLabel,
  useTtsLabel,
  onChoose,
}: {
  variant: PresentationVariant;
  postProductionLabel: string;
  useTtsLabel: string;
  onChoose: (variant: PresentationVariant) => void;
}) {
  return (
    <div className="flex rounded-md bg-black/70 p-0.5 text-white">
      <VariantButton
        active={variant === "post_production"}
        label={postProductionLabel}
        onClick={() => onChoose("post_production")}
      />
      <VariantButton
        active={variant === "use_tts"}
        label={useTtsLabel}
        onClick={() => onChoose("use_tts")}
      />
    </div>
  );
}

function VariantButton({ active, label, onClick }: { active: boolean; label: string; onClick: () => void }) {
  return (
    <Toggle size="sm" pressed={active} onPressedChange={() => onClick()}>
      {label}
    </Toggle>
  );
}
