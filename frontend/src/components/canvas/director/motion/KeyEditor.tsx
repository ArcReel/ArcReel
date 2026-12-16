import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import type { DirectorCamera, DirectorObject, DirectorScene } from "@/types/director";
import { targetPoint } from "../camera-model";
import { NumericField, VectorField } from "../Inspector";
import { degrees, quaternion } from "../scene-model";
import { evaluate } from "./evaluate";
import { PathEditor } from "./PathEditor";
import { MAX_KEYS, type DirectorMotion, type Interpolation, type Property, type Track } from "./tracks";

export function KeyEditor({ scene, motion, target, ms, seek, save }: {
  scene: DirectorScene; motion: DirectorMotion; target: DirectorObject | DirectorCamera;
  ms: number; seek: (time: number) => void; save: (track: Track) => void;
}) {
  const { t } = useTranslation("dashboard");
  const [property, setProperty] = useState<Property>("position");
  const [interpolation, setInterpolation] = useState<Interpolation>("linear");
  const id = target.id;
  const track: Track = motion.tracks.find((item) => item.target_id === id && item.property === property)
    ?? { target_id: id, property, interpolation, keyframes: [] };
  const index = track.keyframes.findIndex((k) => k.time_ms === ms);
  const key = track.keyframes[index];
  const labels = {
    position: t("director_position"), rotation: t("director_rotation"),
    vertical_fov: t("director_fov"), look_at: t("director_fixed"),
  };
  const properties: Property[] = "look_at" in target ? ["position", "look_at", "vertical_fov"] : ["position", "rotation"];

  function insert<T>(keys: { time_ms: number; value: T }[], value: T) {
    return [...keys.filter((k) => k.time_ms !== ms), { time_ms: ms, value }].sort((a, b) => a.time_ms - b.time_ms);
  }

  function add() {
    // Key the underlying channel even if a follow is currently overriding it.
    const frame = evaluate({ ...scene, motion: { ...motion, follows: [] }, active_camera_id: id }, ms);
    const obj = frame.objects.find((o) => o.id === id);
    const camera = frame.cameras.find((c) => c.id === id);
    if (track.property === "position") {
      save({ ...track, keyframes: insert(track.keyframes, (obj ?? camera ?? target).position) });
    } else if (track.property === "rotation" && obj) {
      save({ ...track, keyframes: insert(track.keyframes, obj.rotation) });
    } else if (track.property === "vertical_fov" && camera) {
      save({ ...track, keyframes: insert(track.keyframes, camera.vertical_fov) });
    } else if (track.property === "look_at" && camera) {
      save({ ...track, keyframes: insert(track.keyframes, targetPoint(frame)) });
    }
  }

  function remove() {
    const next = structuredClone(track);
    next.keyframes.splice(index, 1);
    save(next);
  }

  return (
    <div className="grid min-w-0 gap-2">
      <div className="grid min-w-0 grid-cols-2 gap-1">
        <select aria-label={t("director_property")} value={property}
          className="h-8 min-w-0 rounded-md border bg-background px-2"
          onChange={(e) => setProperty(e.target.value as Property)}>
          {properties.map((p) => <option key={p} value={p}>{labels[p]}</option>)}
        </select>
        <select aria-label={t("director_interpolation")} value={track.interpolation}
          className="h-8 min-w-0 rounded-md border bg-background px-2" onChange={(event) => {
            const next = event.target.value as Interpolation;
            setInterpolation(next);
            if (track.keyframes.length) save({ ...track, interpolation: next });
          }}>
          <option value="linear">{t("director_linear")}</option>
          <option value="ease">{t("director_ease")}</option>
          <option value="step">{t("director_step")}</option>
        </select>
      </div>
      <div className="flex min-w-0 flex-wrap items-center gap-1">
        <select aria-label={t("director_keyframes")} className="h-7 min-w-0 flex-1 rounded-md border bg-background"
          value={key ? ms : ""} onChange={(event) => seek(Number(event.target.value))}>
          <option value="" disabled>{t("director_keyframes")} · {track.keyframes.length}</option>
          {track.keyframes.map((k) => <option key={k.time_ms} value={k.time_ms}>{k.time_ms} ms</option>)}
        </select>
        {key
          ? <Button size="xs" variant="destructive" onClick={remove}>{t("director_delete_keyframe")}</Button>
          : <Button size="xs" disabled={track.keyframes.length >= MAX_KEYS} onClick={add}>{t("director_add_keyframe")}</Button>}
      </div>
      {key && track.property === "rotation" && (
        <VectorField label={labels.rotation} value={degrees(track.keyframes[index].value)} step={1}
          onChange={(v) => save({ ...track, keyframes: insert(track.keyframes, quaternion(v)) })} />
      )}
      {key && track.property === "vertical_fov" && (
        <NumericField label={labels.vertical_fov} min={1} max={179} value={track.keyframes[index].value}
          onChange={(v) => save({ ...track, keyframes: insert(track.keyframes, v) })} />
      )}
      {key && (track.property === "position" || track.property === "look_at") && (
        <VectorField label={labels[property]} value={track.keyframes[index].value}
          onChange={(v) => save({ ...track, keyframes: insert(track.keyframes, v) })} />
      )}
      {property === "position" && (
        <PathEditor scene={scene} duration={motion.duration_ms} target={target} apply={(path) => {
          setProperty(path.property);
          save({ ...path, interpolation: track.interpolation });
        }} />
      )}
    </div>
  );
}
