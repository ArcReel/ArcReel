import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Pause, Play } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { useAppStore } from "@/stores/app-store";

function formatAudioDuration(seconds: number | null): string {
  if (seconds == null || !Number.isFinite(seconds)) return "--:--";
  const total = Math.round(seconds);
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${s.toString().padStart(2, "0")}`;
}

export function InlineAudioPlayer({ src, label, description }: { src: string; label: string; description?: string }) {
  const { t } = useTranslation("dashboard");
  const audioRef = useRef<HTMLAudioElement>(null);
  const [playing, setPlaying] = useState(false);
  const [progress, setProgress] = useState(0);
  const [duration, setDuration] = useState<number | null>(null);

  return (
    <>
      <Button
        variant="outline"
        size="icon-sm"
        className="motion-safe:active:scale-[0.97]"
        onClick={() => {
          const el = audioRef.current;
          if (!el) return;
          if (playing) el.pause();
          else void el.play().catch(() => {
            if (el === audioRef.current) useAppStore.getState().pushToast(t("audio_play_failed"), "error");
          });
        }}
        aria-description={description}
        aria-label={playing ? t("pause_audio_sample") : t("play_audio_sample")}
      >
        {playing ? <Pause aria-hidden /> : <Play aria-hidden />}
      </Button>
      <Progress value={Math.round(progress * 100)} aria-label={label} className="min-w-0 flex-1" />
      <span className="shrink-0 text-xs text-muted-foreground tabular-nums">{formatAudioDuration(duration)}</span>
      {/* eslint-disable-next-line jsx-a11y/media-has-caption -- 试听没有定时字幕轨，旁白原文由播放按钮描述。 */}
      <audio
        ref={audioRef}
        src={src}
        preload="metadata"
        className="hidden"
        onPlay={() => setPlaying(true)}
        onPause={() => setPlaying(false)}
        onLoadedMetadata={(e) => setDuration(e.currentTarget.duration)}
        onTimeUpdate={(e) => {
          const el = e.currentTarget;
          setProgress(el.duration ? el.currentTime / el.duration : 0);
        }}
        onEnded={(e) => {
          e.currentTarget.currentTime = 0;
          setPlaying(false);
          setProgress(0);
        }}
      />
    </>
  );
}
