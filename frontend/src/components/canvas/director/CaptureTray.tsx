import { useTranslation } from "react-i18next";
import { Download, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { DirectorScene } from "@/types/director";
import { downloadBlob } from "@/utils/download";
import { isCurrent, type Candidate } from "./capture";
import { activeCamera } from "./camera-model";
import { cameraLabel, proxyLabel } from "./display-labels";

interface TrayProps {
  scene: DirectorScene;
  candidates: Candidate[];
  digest: string | null;
  disabled: boolean;
  apply: (item: Candidate) => void;
  restore: (item: Candidate) => void;
  remove: (item: Candidate) => void;
}

export function CaptureTray({ scene, candidates, digest, disabled, apply, restore, remove }: TrayProps) {
  const { t } = useTranslation("dashboard");
  if (!candidates.length) return null;
  return (
    <section className="relative flex max-h-64 shrink-0 gap-3 overflow-auto border-t bg-muted/30 p-3">
      {candidates.map((item) => {
        const camera = activeCamera(item.scene);
        const current = isCurrent(item, scene, digest);
        return (
          <article key={item.url} className="flex w-96 max-w-full shrink-0 gap-3 text-xs">
            <img src={item.url} alt={t("director_candidate")} className="h-32 w-1/3 rounded-md bg-muted object-contain" />
            <div className="min-w-0 flex-1 space-y-1.5 wrap-anywhere">
              <div className="flex items-center gap-1">
                <strong className="min-w-0 flex-1 truncate">{cameraLabel(t, camera)} · {item.scene.aspect_ratio}</strong>
                <Button size="icon-xs" variant="ghost" aria-label={t("common:export")}
                  onClick={() => downloadBlob(item.image, "composition.png")}><Download /></Button>
                <Button size="icon-xs" variant="ghost" aria-label={t("common:delete")} onClick={() => remove(item)}><X /></Button>
              </div>
              {item.mapping.map(({ object_id, name, proxy }) => (
                <p key={object_id} className="flex items-center gap-1">
                  <svg className="size-3 shrink-0" viewBox="0 0 12 12" aria-hidden>
                    <circle cx="6" cy="6" r="5" fill={proxy} stroke="currentColor" />
                  </svg>
                  {proxyLabel(t, proxy)} · {name}
                </p>
              ))}
              {current && item.preview ? (
                <>
                  <p>
                    {item.preview.model && `${item.preview.model} · `}
                    {t("storyboard_reference_count", { count: item.preview.reference_count })}
                    {item.preview.max_reference_images != null && ` / ${item.preview.max_reference_images}`}
                  </p>
                  <p className="text-muted-foreground">{t("director_effect")}</p>
                  {item.preview.affected?.length ? (
                    <p className="text-warn">
                      {item.preview.affected.map((kind) => kind === "video_clip" ? t("media_video_title") :
                        kind === "storyboard_image" ? t("media_storyboard_title") : kind).join(" · ")}
                    </p>
                  ) : null}
                  {item.preview.warnings.map((warning) => <p key={warning} className="text-warn">{warning}</p>)}
                  <Button disabled={disabled} size="sm" onClick={() => apply(item)}>{t("director_apply")}</Button>
                </>
              ) : (
                <>
                  <p className="text-warn">{t(current ? "director_preview_failed" : "director_stale")}</p>
                  <Button size="xs" variant="outline" disabled={disabled} onClick={() => restore(item)}>
                    {t(current ? "common:retry" : "director_restore_capture")}
                  </Button>
                </>
              )}
            </div>
          </article>
        );
      })}
    </section>
  );
}
