import { useState, type RefObject } from "react";
import { MathUtils } from "three";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { DirectorCamera, DirectorScene } from "@/types/director";
import { downloadBlob } from "@/utils/download";
import { activeCamera, targetPoint } from "./camera-model";
import { cameraLabel } from "./display-labels";
import type { ViewControls } from "./DirectorViewport";
import { NumericField, VectorField } from "./Inspector";

export function CameraPanel({ scene, edit, controls, ready }: {
  scene: DirectorScene; edit: (scene: DirectorScene) => void; controls: RefObject<ViewControls | null>; ready: boolean;
}) {
  const { t } = useTranslation("dashboard");
  const [exportState, setExportState] = useState<"idle" | "busy" | "failed">("idle");
  async function exportControls() {
    const view = controls.current;
    if (!view || exportState === "busy") return;
    setExportState("busy");
    try {
      const archive = await view.exportControls();
      if (controls.current) downloadBlob(archive, "director-controls.zip");
      setExportState("idle");
    } catch {
      setExportState("failed");
    }
  }
  const camera = activeCamera(scene);
  const update = (patch: Partial<DirectorCamera>) => edit({
    ...scene, cameras: scene.cameras.map((c) => c.id === camera.id ? { ...c, ...patch } : c),
  });
  const add = (next: DirectorCamera) => {
    const cameras = [...scene.cameras, { ...next, name: `${t("director_camera")} ${scene.cameras.length + 1}` }];
    edit({ ...scene, cameras, active_camera_id: next.id });
  };
  const full = scene.cameras.length >= 32;
  return (
    <section key={camera.id} className="grid min-w-0 gap-3">
      <h3 className="text-sm font-medium">{t("director_camera")} · {scene.aspect_ratio}</h3>
      <select aria-label={t("director_camera")} className="h-8 min-w-0 rounded-md border bg-background px-2"
        value={camera.id} onChange={(event) => edit({ ...scene, active_camera_id: event.target.value })}>
        {scene.cameras.map((item) => <option value={item.id} key={item.id}>{cameraLabel(t, item)}</option>)}
      </select>
      <div className="flex flex-wrap gap-1">
        <Button size="xs" variant="outline" disabled={full || !ready} onClick={() => {
          if (controls.current) add(controls.current.camera());
        }}>{t("director_from_view")}</Button>
        <Button size="xs" variant="outline" disabled={full} onClick={() => add({ ...camera, id: MathUtils.generateUUID() })}>
          {t("common:copy")}
        </Button>
        <Button size="xs" variant="destructive" disabled={scene.cameras.length < 2} onClick={() => {
          const cameras = scene.cameras.filter((c) => c.id !== camera.id);
          edit({ ...scene, cameras, active_camera_id: cameras[0].id });
        }}>{t("common:delete")}</Button>
      </div>
      <Input aria-label={t("director_camera_name")} value={camera.name ?? ""} placeholder={cameraLabel(t, camera)}
        maxLength={128} onChange={(event) => update({ name: event.target.value || null })} />
      <VectorField label={t("director_camera_position")} value={camera.position} onChange={(position) => update({ position })} />
      <div className="flex items-center justify-between gap-2">
        <span>{t("director_fov")}</span>
        <div className="w-24">
          <NumericField label={t("director_fov")} value={camera.vertical_fov} min={1} max={179} step={1}
            onChange={(vertical_fov) => update({ vertical_fov })} />
        </div>
      </div>
      <label className="grid gap-1">
        {t("director_target")}
        <select className="h-8 min-w-0 rounded-md border bg-background px-2"
          value={camera.look_at.object_id ?? ""} onChange={(event) => {
            const object_id = event.target.value;
            update({ look_at: object_id ? { object_id } : { point: targetPoint(scene) } });
          }}>
          <option value="">{t("director_fixed")}</option>
          {scene.objects.map((o, i) => (
            <option key={o.id} value={o.id}>{i + 1} · {o.name ?? o.asset?.name ?? t(`director_${o.kind}`)}</option>
          ))}
        </select>
      </label>
      {camera.look_at.point && <VectorField label={t("director_fixed")} value={camera.look_at.point}
        onChange={(point) => update({ look_at: { point } })} />}
      <Button size="sm" variant="outline" disabled={!ready || exportState === "busy"}
        aria-busy={exportState === "busy"} onClick={() => void exportControls()}>
        {t("director_export_controls")}
      </Button>
      {exportState === "failed" && <p role="alert">{t("director_export_failed")}</p>}
    </section>
  );
}
