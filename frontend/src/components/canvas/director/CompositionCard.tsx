import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { directorApi, type CompositionRef, type DirectorShot, type DirectorState } from "@/api/director";
import { isResourceBusy } from "@/stores/tasks-store";
import { useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { errMsg } from "@/utils/async";
import { refreshAfterWrite } from "../shared/refreshAfterWrite";
import type { DirectorScene } from "@/types/director";
import { cameraLabel } from "./display-labels";

interface CardProps {
  shot: DirectorShot;
  applied: CompositionRef;
  disabled: boolean;
  canRemove: boolean;
  beforeRemove?: () => Promise<boolean>;
  onRemoved?: (result: DirectorState) => void;
  onRestore?: (scene: DirectorScene) => void;
  changed?: boolean;
  onSubmitting?: (busy: boolean) => void;
}

export function CompositionCard({
  shot, applied, disabled, canRemove, beforeRemove, onRemoved, onRestore, changed, onSubmitting,
}: CardProps) {
  const { t } = useTranslation("dashboard");
  const [snapshot, setSnapshot] = useState<Awaited<ReturnType<typeof directorApi.getApplied>>>(null);
  const [image, setImage] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const { projectName, episode, resourceId } = shot;
  useLeaveGuard({ dirty: false, saving: busy, save: () => Promise.resolve(true) });
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let url: string | undefined;
    const load = async () => {
      const data = await directorApi.getApplied({ projectName, episode, resourceId }, signal);
      if (!data || signal.aborted) return;
      setSnapshot(data);
      const blob = await directorApi.getAppliedImage(data.image_url, signal);
      if (signal.aborted) return;
      url = URL.createObjectURL(blob);
      setImage(url);
    };
    void load().catch((err) => { if (!signal.aborted) setError(errMsg(err)); });
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [projectName, episode, resourceId, applied.image_digest, applied.scene_digest]);

  const remove = async () => {
    if (busy || disabled || !canRemove) return;
    setBusy(true);
    onSubmitting?.(true);
    setError("");
    try {
      if (beforeRemove && !(await beforeRemove())) return;
      const latest = await directorApi.getScene(shot);
      if (latest.applied?.image_digest !== applied.image_digest ||
          latest.applied.scene_digest !== applied.scene_digest || latest.applied.camera_id !== applied.camera_id) {
        throw new Error(t("director_conflict"));
      }
      if (isResourceBusy("storyboard", projectName, resourceId)) throw new Error(t("director_busy"));
      const result = await directorApi.remove(shot, latest.script_fingerprint);
      if (await refreshAfterWrite(projectName, t, { scope: { episodes: [episode] } }) !== "success") {
        setError(t("common:write_refresh_failed"));
        return;
      }
      onRemoved?.(result);
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setBusy(false);
      onSubmitting?.(false);
    }
  };
  const camera = snapshot?.scene.cameras.find((c) => c.id === applied.camera_id);
  return (
    <section className="flex flex-wrap items-center gap-3 rounded-lg border bg-muted/30 p-3 text-xs">
      {image && <img className="h-20 w-28 rounded-md bg-muted object-contain" src={image} alt={t("director_applied")} />}
      <div className="min-w-0 flex-1 space-y-1 wrap-anywhere">
        <h3 className="font-medium">{t("director_applied")}</h3>
        <p>{cameraLabel(t, camera ?? { id: applied.camera_id })} · {applied.aspect_ratio}</p>
        {changed && <p className="text-warn">{t("director_changed")}</p>}
        <div className="flex flex-wrap gap-1">
          {snapshot && onRestore &&
            <Button size="xs" variant="outline" disabled={busy || disabled} onClick={() => onRestore(snapshot.scene)}>
              {t("director_restore")}
            </Button>}
          {canRemove &&
            <Button size="xs" variant="destructive" disabled={busy || disabled} onClick={() => void remove()}>
              {t("director_remove")}
            </Button>}
        </div>
      </div>
      {error && <p className="w-full text-destructive" role="alert">{error}</p>}
    </section>
  );
}
