import { useState } from "react";
import { MathUtils } from "three";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { DirectorObject, DirectorScene, DirectorVec3 } from "@/types/director";
import { PosePanel } from "./PosePanel";
import { degrees, duplicateObject, quaternion, removeObject, setPose, transformObject } from "./scene-model";

export function NumericField({ label, value, onChange, min = -1000, max = 1000, step = 0.1 }: {
  label: string; value: number; onChange: (v: number) => void; min?: number; max?: number; step?: number;
}) {
  const [text, setText] = useState<string | null>(null);
  return (
    <Input
      aria-label={label} type="number" mono min={min} max={max} step={step}
      value={text ?? Number(value.toFixed(3))}
      onChange={(event) => setText(event.target.value)}
      onKeyDown={(event) => {
        if (event.key === "Enter") event.currentTarget.blur();
        if (event.key === "Escape") {
          event.stopPropagation();
          setText(null);
        }
      }}
      onBlur={() => {
        if (text && Number.isFinite(Number(text))) onChange(Math.min(max, Math.max(min, Number(text))));
        setText(null);
      }}
    />
  );
}

export function VectorField({ label, value, onChange, min, step }: {
  label: string; value: DirectorVec3; onChange: (v: DirectorVec3) => void; min?: number; step?: number;
}) {
  return (
    <fieldset className="grid min-w-0 grid-cols-3 gap-1">
      <legend className="mb-1 text-xs text-muted-foreground">{label}</legend>
      {["X", "Y", "Z"].map((axis, i) => (
        <div key={axis} className="min-w-0">
          <span className="text-xs text-muted-foreground">{axis}</span>
          <NumericField label={`${label} ${axis}`} value={value[i]} min={min} step={step} onChange={(next) => {
            const result: DirectorVec3 = [...value];
            result[i] = next;
            onChange(result);
          }} />
        </div>
      ))}
    </fieldset>
  );
}

export function Inspector({ scene, object, assets, edit, select }: {
  scene: DirectorScene; object: DirectorObject; assets: string[];
  edit: (scene: DirectorScene) => void; select: (id: string | null) => void;
}) {
  const { t } = useTranslation("dashboard");
  const replace = (next: DirectorObject) => edit({ ...scene, objects: scene.objects.map((o) => o.id === object.id ? next : o) });
  const groups = [...new Set(scene.objects.flatMap((o) => o.group_id ? [o.group_id] : []))];
  return (
    <section className="grid min-w-0 gap-3 border-b pb-4">
      <label className="grid gap-1">
        {t("director_name")}
        <Input value={object.name ?? ""} maxLength={128} placeholder={object.asset?.name ?? t(`director_${object.kind}`)}
          onChange={(e) => replace({ ...object, name: e.target.value || null })} />
      </label>
      {object.kind === "actor" && (
        <>
          <label className="grid gap-1">
            {t("director_binding")}
            <select className="h-8 min-w-0 rounded-md border bg-background px-2" value={object.asset?.name ?? ""}
              onChange={(event) => {
                const name = event.target.value;
                replace({ ...object, asset: name ? { type: "character", name } : null });
              }}>
              <option value="">{t("director_unbound")}</option>
              {object.asset && !assets.includes(object.asset.name) &&
                <option disabled value={object.asset.name}>{object.asset.name}</option>}
              {assets.map((name) => (
                <option key={name} value={name} disabled={scene.objects.some((o) =>
                  o.id !== object.id && o.kind === "actor" && o.asset?.name === name)}>{name}</option>
              ))}
            </select>
          </label>
          <div className="flex flex-wrap gap-1">
            {(["stand", "sit", "walk"] as const).map((pose) => (
              <Button key={pose} size="xs" variant={object.pose === pose ? "default" : "outline"}
                aria-pressed={object.pose === pose} onClick={() => edit(setPose(scene, object.id, pose))}>
                {t(`director_${pose}`)}
              </Button>
            ))}
          </div>
          <PosePanel actor={object} onChange={replace} />
        </>
      )}
      <VectorField label={t("director_position")} value={object.position}
        onChange={(position) => edit(transformObject(scene, object.id, { position }))} />
      <VectorField label={t("director_rotation")} value={degrees(object.rotation)} step={1}
        onChange={(euler) => edit(transformObject(scene, object.id, { rotation: quaternion(euler) }))} />
      <VectorField label={t("director_scale")} value={object.scale} min={0.01}
        onChange={(scale) => edit(transformObject(scene, object.id, { scale }))} />
      <label className="grid gap-1">
        {t("director_group")}
        <select className="h-8 min-w-0 rounded-md border bg-background px-2" value={object.group_id ?? ""}
          onChange={(event) => {
            const id = event.target.value;
            replace({ ...object, group_id: id === "+" ? MathUtils.generateUUID() : id || null });
          }}>
          <option value="">{t("director_ungroup")}</option>
          {groups.map((id, index) => <option key={id} value={id}>{t("director_group")} {index + 1}</option>)}
          <option value="+">{t("director_new_group")}</option>
        </select>
      </label>
      <div className="flex flex-wrap gap-1">
        <Button size="xs" variant="outline" onClick={() => {
          const copy = duplicateObject(scene, object.id);
          edit(copy);
          select(copy.objects.at(-1)!.id);
        }}>{t("common:copy")}</Button>
        <Button size="xs" variant="destructive" onClick={() => {
          edit(removeObject(scene, object.id));
          select(null);
        }}>{t("common:delete")}</Button>
      </div>
    </section>
  );
}
