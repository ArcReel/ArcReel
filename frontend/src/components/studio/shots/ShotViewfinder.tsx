import { useContext, useState, type DragEvent } from "react";
import { useTranslation } from "react-i18next";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { materialsApi } from "@/api/materials";
import { Button } from "@/components/ui/button";
import { useAppStore } from "@/stores/app-store";
import type { LibraryItem } from "@/types/materials";
import { errMsg } from "@/utils/async";
import { humanizePromptText } from "@/utils/reference-mentions";
import { PickerButton } from "../materials/MaterialPickerDialog";
import { useStudio } from "../studio-context";
import { ShotGridSplit } from "./ShotGridSplit";
import { useShotRead, useShotsView, type ShotFacts } from "./episode-shots";
import { PreviewActions } from "./ShotPreviewLayout";

export function useShotMaterial(id: string, file: string) {
  const { t } = useTranslation("dashboard");
  const { location: { project } } = useStudio();
  return async (target_kind: "storyboard" | "end_frame", item?: LibraryItem) => {
    if (!item) await materialsApi.clearEnd(project, id, file);
    else if ("id" in item) await materialsApi.apply(project, item.id, { target_kind, unit_id: id, script_file: file });
    else await materialsApi.selectEnd(project, id, file, item.relative_path);
    await refreshAfterWrite(project, t);
  };
}

export function ShotViewfinder({ shot, file, video, disabled }: {
  shot: ShotFacts; file: string; video: boolean; disabled: boolean;
}) {
  const { t } = useTranslation("dashboard");
  const { location: { project } } = useStudio();
  const { shots } = useShotRead();
  const [, , selectPreview] = useShotsView();
  const actions = useContext(PreviewActions);
  const apply = useShotMaterial(shot.id, file);
  const [uploading, setUploading] = useState(false);
  const unavailable = disabled || uploading;
  const needsImage = video && !shot.reference && (!shot.image || shot.status?.storyboard_status === "stale");
  const rawPrompt = (video ? shot.row.video_prompt : shot.row.image_prompt) || shot.excerpt;
  const prompt =
    video && shot.row.video_prompt
      ? humanizePromptText(shot.row.video_prompt, { formatMentions: false })
      : rawPrompt;
  const drop = async (event: DragEvent) => {
    if (!(event.target instanceof Node) || !event.currentTarget.contains(event.target)) return;
    event.preventDefault();
    const image = event.dataTransfer.files[0];
    if (video || unavailable || !image) return;
    setUploading(true);
    try {
      if (!image.type.startsWith("image/")) throw new Error(t("mat_invalid"));
      await apply("storyboard", await materialsApi.upload(project, image));
    } catch (error) {
      useAppStore.getState().pushToast(errMsg(error), "error");
    } finally {
      setUploading(false);
    }
  };

  const empty = <div className="absolute inset-0 bg-background text-foreground dark:bg-muted/80"
    onDragOver={event => {
      if (!(event.target instanceof Node) || !event.currentTarget.contains(event.target)) return;
      event.preventDefault();
    }}
    onDrop={event => void drop(event)} aria-busy={uploading}>
    <div className="flex size-full flex-col overflow-y-auto p-5 text-center">
      <div className="mx-auto my-auto w-full max-w-sm space-y-3">
        <div className="space-y-1.5">
          <p className="truncate text-xs font-medium text-muted-foreground">
            <span className="font-mono">{shot.id}</span>{shot.row.note && ` · ${shot.row.note}`}
          </p>
          <h3 className="text-base font-semibold">{t(video ? "shots_no_video" : "shots_no_image")}</h3>
          {prompt && <p className="line-clamp-3 text-sm leading-relaxed text-muted-foreground wrap-anywhere">{prompt}</p>}
        </div>
        <div className="flex flex-wrap items-center justify-center gap-2">
          {needsImage ? <Button size="sm" className="rounded-full px-4" onClick={() => selectPreview("image")}>
            {t(shot.image ? "shots_video_needs_fresh_image" : "shots_storyboard_first")}
          </Button> : <div ref={video ? actions?.setVideo : actions?.setImage} inert={uploading} />}
          {!video && <PickerButton compact projectName={project} purpose="storyboard" label={t("shots_pick_storyboard")}
            disabled={unavailable} onPick={([item]) => apply("storyboard", item)} />}
        </div>
      </div>
    </div>
  </div>;
  return video ? empty : <ShotGridSplit stage shot={shot} shots={shots} disabled={unavailable}>{empty}</ShotGridSplit>;
}
