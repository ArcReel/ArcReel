import { useEffect, useEffectEvent, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { DirectorScene } from "@/types/director";
import { cameraLabel } from "./display-labels";
import { NumericField } from "./Inspector";
import { crossesWall } from "./motion/evaluate";
import { FollowEditor } from "./motion/FollowEditor";
import { KeyEditor } from "./motion/KeyEditor";
import {
  emptyMotion, FPS, MAX_DURATION_MS, MAX_MARKERS, scaleMotion, setTrack, type DirectorMotion,
} from "./motion/tracks";

interface Props {
  scene: DirectorScene;
  edit: (scene: DirectorScene) => void;
  timeMs: number;
  seek: (ms: number) => void;
  shotDurationMs?: number;
}

function DurationEditor({ motion, shotDurationMs, apply }: {
  motion: DirectorMotion; shotDurationMs?: number; apply: (next: DirectorMotion) => void;
}) {
  const { t } = useTranslation("dashboard");
  const [pending, setPending] = useState<string | null>(null);
  const [keep, setKeep] = useState(false);
  const target = pending !== null ? Number(pending) : keep ? undefined : shotDurationMs;
  const changed = target !== undefined && target !== motion.duration_ms;
  const scaled = changed ? scaleMotion(motion, target) : null;
  return (
    <div className="grid min-w-0 gap-1">
      <label className="flex min-w-0 items-center justify-between gap-2">
        {t("director_duration_ms")}
        <Input className="w-24" mono type="number" min={1} max={MAX_DURATION_MS} step={1}
          value={pending ?? motion.duration_ms} onChange={(event) => setPending(event.target.value)} />
      </label>
      {changed && (
        <div className="flex flex-wrap gap-1">
          {pending === null && <p role="status">{t("director_shot_duration", { ms: target })}</p>}
          <Button size="xs" disabled={!scaled} onClick={() => scaled && apply(scaled)}>{t("director_scale_motion")}</Button>
          <Button size="xs" variant="outline" onClick={() => {
            setPending(null);
            setKeep(true);
          }}>{t("director_keep_duration")}</Button>
          {!scaled && <p role="alert" className="text-destructive">{t("director_invalid_duration")}</p>}
        </div>
      )}
    </div>
  );
}

export function MotionTimeline({ scene, edit, timeMs, seek, shotDurationMs }: Props) {
  const { t } = useTranslation("dashboard");
  const motion = scene.motion ?? emptyMotion();
  const duration = motion.duration_ms;
  const ms = Math.max(0, Math.min(duration, Math.round(timeMs)));
  const [targetId, setTargetId] = useState("");
  const [from, setFrom] = useState<number | null>(null);
  const playing = from !== null;
  const targets = [...scene.objects, ...scene.cameras];
  const target = targets.find((item) => item.id === targetId) ?? targets[0];
  const marked = motion.markers.includes(ms);
  const save = (next: DirectorMotion) => edit({ ...scene, motion: next });
  const onTick = useEffectEvent((time: number) => seek(time));

  useEffect(() => {
    if (from === null) return;
    const start = performance.now();
    let frame: number;
    function advance(now: number) {
      const time = Math.min(duration, Math.round((from ?? 0) + Math.max(0, now - start)));
      onTick(time);
      if (time === duration) setFrom(null);
      else frame = requestAnimationFrame(advance);
    }
    frame = requestAnimationFrame(advance);
    return () => cancelAnimationFrame(frame);
  }, [from, duration]);

  function jump(time: number) {
    setFrom(null);
    seek(Math.min(duration, Math.max(0, Math.round(time))));
  }

  function step(direction: -1 | 1) {
    const nearest = Math.round(ms * FPS / 1000);
    const frameTime = Math.round(nearest * 1000 / FPS);
    const index = (frameTime - ms) * direction > 0 ? nearest : nearest + direction;
    jump(index * 1000 / FPS);
  }

  return (
    <section aria-label={t("director_motion")} className="grid min-w-0 gap-2 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-1">
        <h3 className="text-sm font-medium">{t("director_motion")}</h3>
        <span className="font-mono tabular-nums">{ms} / {duration} ms</span>
      </div>
      <input aria-label={t("director_time_ms")} type="range" min={0} max={duration} step={1}
        value={ms} aria-valuetext={`${ms} ms`} className="h-6 w-full min-w-0 accent-primary"
        onChange={(event) => jump(event.target.valueAsNumber)} />
      <div className="flex flex-wrap items-center gap-1">
        <Button size="xs" variant="outline" disabled={!ms} onClick={() => step(-1)}>{t("director_previous_frame")}</Button>
        <Button size="xs" onClick={() => {
          if (playing) setFrom(null);
          else setFrom(ms === duration ? 0 : ms);
        }}>{playing ? t("director_pause") : t("director_play")}</Button>
        <Button size="xs" variant="outline" disabled={ms === duration} onClick={() => step(1)}>{t("director_next_frame")}</Button>
        <div className="w-20">
          <NumericField label={t("director_time_ms")} value={ms} min={0} max={duration} step={1} onChange={jump} />
        </div>
      </div>
      {crossesWall(scene, ms) && <p role="status" className="text-destructive">{t("director_wall_warning")}</p>}
      <fieldset className="grid min-w-0 gap-2" disabled={playing}>
        <DurationEditor key={`${duration}:${shotDurationMs}`} motion={motion} shotDurationMs={shotDurationMs} apply={(next) => {
          save(next);
          seek(Math.round(ms * next.duration_ms / duration));
        }} />
        <div className="flex flex-wrap gap-1">
          <Button variant="outline" size="xs" disabled={!marked && motion.markers.length >= MAX_MARKERS}
            onClick={() => save({ ...motion, markers: marked
              ? motion.markers.filter((time) => time !== ms) : [...motion.markers, ms].sort((a, b) => a - b) })}>
            {marked ? t("director_delete_marker") : t("director_add_marker")}
          </Button>
          {motion.markers.length > 0 && (
            <select aria-label={t("director_markers")} value={marked ? ms : ""}
              className="h-6 min-w-0 flex-1 rounded-md border bg-background" onChange={(e) => jump(Number(e.target.value))}>
              <option value="" disabled>{t("director_markers")}</option>
              {motion.markers.map((time) => <option value={time} key={time}>{time} ms</option>)}
            </select>
          )}
        </div>
        <select aria-label={t("director_motion_target")} value={target.id}
          className="h-8 min-w-0 rounded-md border bg-background px-2" onChange={(event) => setTargetId(event.target.value)}>
          {targets.map((item, index) => (
            <option value={item.id} key={item.id}>
              {"kind" in item ? `${index + 1} · ${item.name ?? item.asset?.name ?? t(`director_${item.kind}`)}`
                : `${t("director_camera")} · ${cameraLabel(t, item)}`}
            </option>
          ))}
        </select>
        <KeyEditor key={target.id} scene={scene} motion={motion} target={target} ms={ms} seek={jump}
          save={(track) => save(setTrack(motion, track))} />
        <FollowEditor motion={motion} objects={scene.objects} camera={"look_at" in target} target={target.id}
          save={(follows) => save({ ...motion, follows })} />
      </fieldset>
    </section>
  );
}
