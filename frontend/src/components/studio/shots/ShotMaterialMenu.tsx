import { useTranslation } from "react-i18next";
import { MaterialMenu, SaveToGlobal } from "../shared/SaveToGlobal";
import { useReviewableGrids } from "./ShotGridSplit";
import type { ShotFacts } from "./episode-shots";

export function ShotMaterialMenu({ project, shot, className }: { project: string; shot: ShotFacts; className?: string }) {
  const { t } = useTranslation("dashboard");
  const grids = useReviewableGrids(shot);
  const image = shot.image && shot.status?.storyboard_status !== "missing";
  const video = shot.video && shot.status?.video_status !== "missing";
  if (!image && !video && !shot.row.end_frame_image && !grids.length) return null;
  return (
    <MaterialMenu name={shot.id} className={className}>
      {image && <SaveToGlobal project={project} resource="storyboards" id={shot.id} media={t("mat_storyboard")} />}
      {shot.row.end_frame_image && <SaveToGlobal project={project} resource="end_frames" id={shot.id} media={t("mat_end_frame")} />}
      {grids.map(grid => <SaveToGlobal key={grid.id} project={project} resource="grids" id={grid.id}
        media={grids.length > 1 ? t("mat_grid") + " · " + grid.id : t("mat_grid")} />)}
      {video && <SaveToGlobal project={project} resource={shot.reference ? "reference_videos" : "videos"}
        id={shot.id} media={t("mat_shot_video")} />}
    </MaterialMenu>
  );
}
