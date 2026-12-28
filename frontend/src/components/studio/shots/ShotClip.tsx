import { useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

/** 预览和查看器只在展示同一当前片段时交接进度，历史版本独立播放。 */
export function ShotClip({ src, videoRef, covered = false, previewRef, onExpand }: {
  src: string;
  videoRef?: React.RefObject<HTMLVideoElement | null>;
  covered?: boolean;
  onExpand?: () => void;
  previewRef?: React.RefObject<HTMLVideoElement | null>;
}) {
  const { t } = useTranslation("dashboard");
  const local = useRef<HTMLVideoElement>(null);
  const ref = videoRef ?? local;
  // 舞台先读元数据再显示原生控件，避免短片已经就绪时加载环仍盖住画面。
  const [controlsFor, setControlsFor] = useState<string>();
  useLayoutEffect(() => {
    const video = ref.current;
    if (!video || covered) return;
    const preview = previewRef?.current;
    const pause = () => video.pause();
    document.addEventListener("visibilitychange", pause);
    return () => {
      document.removeEventListener("visibilitychange", pause);
      pause();
      if (preview && preview.src === video.src && video.readyState >= HTMLMediaElement.HAVE_METADATA) {
        preview.currentTime = video.currentTime;
      }
    };
  }, [ref, src, covered, previewRef]);
  const sync = (video: HTMLVideoElement) => {
    if (onExpand) setControlsFor(src);
    const preview = previewRef?.current;
    if (preview && preview.src === video.src) video.currentTime = preview.currentTime;
  };

  const showControls = () => setControlsFor(src);
  // eslint-disable-next-line jsx-a11y/media-has-caption -- 单镜片段与历史版本的原始媒体；对白字幕在成片读取器里叠加
  const clip = <video ref={ref} key={src} src={src} onLoadedMetadata={(event) => sync(event.currentTarget)} preload="metadata"
    controls={!previewRef && (!onExpand || controlsFor === src)} onError={showControls} onSuspend={showControls}
    playsInline className="size-full object-contain" />;
  return onExpand ? <div className="relative size-full">{clip}
    <button type="button" data-preview-media aria-label={t("shots_preview_video")} onClick={onExpand} className="absolute inset-x-0 top-0 bottom-14 cursor-zoom-in" />
  </div> : clip;
}
