import { useTranslation } from "react-i18next";
import type { DirectorObject } from "@/types/director";
import { NumericField } from "../Inspector";
import { focusPoint } from "../scene-model";
import { canFollow } from "./follow";
import type { DirectorMotion, Follow } from "./tracks";

export function FollowEditor({ motion, target, camera, objects, save }: {
  motion: DirectorMotion; target: string; camera: boolean; objects: DirectorObject[]; save: (next: Follow[]) => void;
}) {
  const { t } = useTranslation("dashboard");
  const follow = motion.follows.find((f) => f.target_id === target);
  const other = motion.follows.filter((f) => f.target_id !== target);
  const options = objects.filter((obj) => canFollow(other, target, obj.id));
  if (!options.length && !follow) return null;

  function choose(id: string) {
    const obj = options.find((o) => o.id === id);
    if (!obj) return save(other);
    save([...other, {
      target_id: target, subject_id: id, start_ms: 0, end_ms: motion.duration_ms, distance: 3,
      height: camera ? 1.6 : 0, angle_deg: 0, focus_height: focusPoint(obj)[1] - obj.position[1],
    }]);
  }

  function field(key: Exclude<keyof Follow, "target_id" | "subject_id">, label: string, min = -1000, max = 1000) {
    if (!follow) return null;
    const time = key === "start_ms" || key === "end_ms";
    return (
      <div className="grid min-w-0 gap-1">
        <span className="text-muted-foreground">{label}</span>
        <NumericField label={label} value={follow[key]} min={min} max={max} step={time ? 1 : 0.1}
          onChange={(n) => save([...other, { ...follow, [key]: time ? Math.round(n) : n }])} />
      </div>
    );
  }

  return (
    <div className="grid min-w-0 gap-2">
      <label className="grid min-w-0 gap-1">
        {t("director_follow")}
        <select className="h-8 min-w-0 rounded-md border bg-background px-2"
          value={follow?.subject_id ?? ""} onChange={(event) => choose(event.target.value)}>
          <option value="">{t("director_follow_off")}</option>
          {options.map((obj) => (
            <option key={obj.id} value={obj.id}>
              {objects.indexOf(obj) + 1} · {obj.name ?? obj.asset?.name ?? t(`director_${obj.kind}`)}
            </option>
          ))}
        </select>
      </label>
      {follow && (
        <>
          <div className="grid min-w-0 grid-cols-2 gap-2">
            {field("start_ms", t("director_follow_start"), 0, follow.end_ms - 1)}
            {field("end_ms", t("director_follow_end"), follow.start_ms + 1, motion.duration_ms)}
            {field("distance", t("director_follow_distance"), 0.01)}
            {field("height", t("director_follow_height"))}
            {field("angle_deg", t("director_follow_angle"), -360, 360)}
            {camera && field("focus_height", t("director_focus_height"))}
          </div>
          <p className="text-muted-foreground">{t("director_follow_hint")}</p>
        </>
      )}
    </div>
  );
}
