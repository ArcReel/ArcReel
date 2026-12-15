import { useTranslation } from "react-i18next";
import { Film } from "lucide-react";
import { API } from "@/api";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { useProjectsStore } from "@/stores/projects-store";
import type { AssetSheetStatusRow } from "@/types";
import { episodePosition } from "@/utils/episode-display";
import { useStudio, useStudioProject } from "../studio-context";
import { CrossfadeImage } from "../shared/CrossfadeImage";

export function AssetAppearances({ row }: { row?: AssetSheetStatusRow }) {
  const { t } = useTranslation(["assets", "common"]);
  const { location, openFocus } = useStudio();
  const project = useStudioProject();
  const confirmLeave = useConfirmLeave();
  const fingerprint = useProjectsStore(s => s.getAssetFingerprint);
  if (!row?.appearances?.length || !project) return null;
  return <section className="space-y-2">
    <h3 className="text-sm font-medium">{t("appearances")} · {row.appearances.length}</h3>
    <div className="flex gap-2 overflow-x-auto p-1">
      {row.appearances.map(({ episode_id, shot_id, storyboard }) => {
        const position = episodePosition(project.episodes, episode_id);
        const label = t("common:episode_position_name", { position });
        return <button key={`${episode_id}/${shot_id}`} type="button" aria-label={`${label} · ${shot_id}`}
          className="focus-ring w-24 shrink-0 space-y-1 text-left text-xs hover:text-primary"
          onClick={() => confirmLeave(() => openFocus({ kind: "shot", episode_id, shot_id }))}>
          <span className="surface-media grid aspect-video place-items-center overflow-hidden rounded-lg bg-muted">
            <CrossfadeImage alt="" loading="lazy" className="object-cover"
              src={storyboard ? API.getFileUrl(location.project, storyboard, fingerprint(storyboard), { width: 320 }) : null}
              fallback={<Film aria-hidden className="size-4 text-muted-foreground" />} />
          </span>
          <span className="block truncate">{label}</span><span className="font-mono">{shot_id}</span>
        </button>;
      })}
    </div>
  </section>;
}
