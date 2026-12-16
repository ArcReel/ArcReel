import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { DirectorActor, DirectorVec3 } from "@/types/director";
import { solveIK } from "./rig/ik";
import { isEffector, jointAngles, mirrorPose, poseFrame, resetPose, setJoint } from "./rig/pose";
import { effectors, joints, limits, type Effector, type Joint } from "./rig/skeleton";

type Control = Joint | Effector;

function AxisInput({ axis, value, bounds, onCommit }: {
  axis: string; value: number; bounds?: number[]; onCommit: (value: number) => void;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const [min, max] = bounds ?? [-3, 3];
  if (min === max) return null;
  return (
    <label className="grid min-w-0 gap-1 text-xs text-muted-foreground">
      {axis}
      <Input
        type="number" className="text-foreground" mono
        min={min} max={max} step={bounds ? 1 : 0.01}
        value={draft ?? Number(value.toFixed(3))}
        onChange={(event) => setDraft(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter") event.currentTarget.blur();
          if (event.key === "Escape") {
            event.stopPropagation();
            setDraft(null);
          }
        }}
        onBlur={() => {
          if (draft && Number.isFinite(Number(draft))) onCommit(Math.min(max, Math.max(min, Number(draft))));
          setDraft(null);
        }}
      />
    </label>
  );
}

export function PosePanel({ actor, onChange }: {
  actor: DirectorActor; onChange: (actor: DirectorActor) => void;
}) {
  const { t } = useTranslation("dashboard");
  const [control, setControl] = useState<Control>("torso");
  const ik = isEffector(control);
  const value = ik ? poseFrame(actor).joints[control].toArray() : jointAngles(actor)[control];
  return (
    <div className="grid min-w-0 gap-2">
      <label className="grid min-w-0 gap-1">
        {t("director_pose_joint")}
        <select
          value={control} className="h-8 min-w-0 rounded-md border bg-background px-2"
          onChange={(event) => setControl(event.target.value as Control)}
        >
          <optgroup label={t("director_pose_angles")}>
            {joints.map((name) => <option key={name} value={name}>{t(`director_joint_${name}`)}</option>)}
          </optgroup>
          <optgroup label={t("director_pose_target")}>
            {effectors.map((name) => <option key={name} value={name}>{t(`director_joint_${name}`)}</option>)}
          </optgroup>
        </select>
      </label>
      <fieldset key={`${actor.id}:${control}`} className="grid min-w-0 grid-cols-3 gap-1">
        <legend className="mb-1 text-xs text-muted-foreground">
          {ik ? t("director_pose_target") : t("director_pose_angles")}
        </legend>
        {["X", "Y", "Z"].map((axis, i) => (
          <AxisInput key={axis} axis={axis} value={value[i]} bounds={ik ? undefined : limits[control][i]}
            onCommit={(component) => {
              const next: DirectorVec3 = [...value];
              next[i] = component;
              onChange(ik ? solveIK(actor, control, next) : setJoint(actor, control, next));
            }} />
        ))}
      </fieldset>
      <div className="flex flex-wrap gap-1">
        <Button type="button" size="xs" variant="outline" onClick={() => onChange(mirrorPose(actor))}>
          {t("director_pose_mirror")}
        </Button>
        <Button type="button" size="xs" variant="outline" onClick={() => onChange(resetPose(actor, control))}>
          {t("director_pose_reset_joint")}
        </Button>
        <Button type="button" size="xs" variant="outline" onClick={() => onChange(resetPose(actor))}>
          {t("director_pose_reset")}
        </Button>
      </div>
    </div>
  );
}
