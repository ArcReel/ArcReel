import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { ArrowLeftToLine, Images, X } from "lucide-react";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { normalizeScriptFile, shouldLoadEpisodeScript, useProjectsStore } from "@/stores/projects-store";
import { episodeDisplayName } from "@/utils/episode-display";
import { kindOf, rows, type Shot } from "../script/content";
import { StudioSelect } from "../shared/StudioSelect";
import { useStudio, useStudioProject } from "../studio-context";
import { shotFacts, useShotRead, type ShotFacts } from "./episode-shots";

function useReferenceShots(episode: number | null) {
  const { location } = useStudio();
  const project = useStudioProject();
  const read = useShotRead();
  const entry = episode !== null ? project?.episodes.find((e) => e.episode === episode) : undefined;
  const file = normalizeScriptFile(entry?.script_file);
  const loadable = Boolean(entry && file && shouldLoadEpisodeScript(entry));
  const snapshot = useProjectsStore((s) => s.projectSnapshotRevisions[location.project]);
  const cacheKey = file ? `${location.project}\0${file}` : null;
  const [remote, setRemote] = useState<{ key: string; shots: ShotFacts[] | null }>();
  const local = episode !== null && episode === location.episode;
  useEffect(() => {
    if (episode === null || local || !loadable || !file || !cacheKey) return;
    const controller = new AbortController();
    const { signal } = controller;
    void API.getScript(location.project, file, { signal, speculative: true }).then((result) => {
      if (signal.aborted) return;
      const script = result?.script.episode === episode ? result.script : undefined;
      const kind = project ? kindOf(project, script) : read.kind;
      setRemote({ key: cacheKey, shots: rows(script, kind).map((row) => shotFacts(row, kind)) });
    }).catch(() => { if (!signal.aborted) setRemote({ key: cacheKey, shots: null }); });
    return () => controller.abort();
  }, [episode, local, loadable, file, cacheKey, location.project, project, read.kind, snapshot]);
  if (episode === null) return undefined;
  if (local) return read.shots;
  if (!loadable || !cacheKey) return [];
  return remote?.key === cacheKey ? remote.shots : undefined;
}

export function ShotReferencePicker({ id, value, patch, disabled }: {
  id: string; value: Shot; patch: (next: Shot) => void; disabled: boolean;
}) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const episodes = useStudioProject()?.episodes ?? [];
  const shots = useShotRead().shots;
  const previous = shots[shots.findIndex((shot) => shot.id === id) - 1];
  const [picking, setPicking] = useState<number | null>(null);
  const reference = value.shot_reference;
  const current = location.episode!;
  const pickerEpisode = picking ?? reference?.episode ?? current;
  const pickerChoices = useReferenceShots(picking);
  const linkedChoices = useReferenceShots(reference?.episode ?? null);
  const linked = linkedChoices?.find((shot) => shot.id === reference?.shot_id);
  const options = pickerChoices?.filter((shot) => pickerEpisode !== current || shot.id !== id);
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);
  const label = (number: number) => episodeDisplayName(episodes, number, t, true);
  const thumbnail = (path: string) => <img alt="" className="size-6 shrink-0 rounded object-cover"
    src={API.getFileUrl(location.project, path, fingerprint(path), { width: 160 })} />;
  const choose = (episode: number, shot_id: string) => {
    patch({ shot_reference: { episode, shot_id } });
    setPicking(null);
  };
  const pickerStatus = pickerChoices === undefined ? t("studio_script_loading") : pickerChoices === null ? t("common:load_failed") : null;
  const linkedStatus = linkedChoices === undefined ? t("studio_script_loading") : linkedChoices === null ? t("common:load_failed") : null;
  return <>
    <Button size="xs" variant="outline" className="rounded-full" disabled={disabled || !previous}
      title={previous ? previous.id : t("shot_reference_no_previous")} onClick={() => choose(current, previous.id)}>
      <ArrowLeftToLine />{t("shot_reference_previous")}
    </Button>
    <Popover open={picking !== null} onOpenChange={(open) => setPicking(open ? (reference?.episode ?? current) : null)}>
      <PopoverTrigger render={<Button size="xs" variant="outline" className="rounded-full" disabled={disabled} />}>
        <Images />{t("shot_reference_pick")}
      </PopoverTrigger>
      <PopoverContent align="end" className="glass-surface w-72 gap-2 rounded-xl p-2">
        <StudioSelect label={t("mat_episode")} value={String(pickerEpisode)} onChange={(next) => setPicking(Number(next))}
          className="w-full rounded-lg" options={episodes.map((e) => ({ value: String(e.episode), label: label(e.episode) }))} />
        <div className="max-h-64 overflow-y-auto">
          {!options?.length && <p className="p-2 text-xs text-muted-foreground">{pickerStatus ?? t("shot_reference_empty")}</p>}
          {options?.map((shot) => <Button key={shot.id} variant="ghost" size="sm" disabled={disabled}
            className="w-full justify-start text-xs" aria-pressed={reference?.episode === pickerEpisode && reference.shot_id === shot.id}
            onClick={() => choose(pickerEpisode, shot.id)}>
            {shot.image && thumbnail(shot.image)}
            {shot.id}<span className="truncate text-muted-foreground">{shot.excerpt || shot.row.image_prompt}</span>
          </Button>)}
        </div>
      </PopoverContent>
    </Popover>
    {reference && <div className="flex w-full min-w-0 flex-wrap items-center gap-1.5 text-xs">
      {linked?.image && thumbnail(linked.image)}
      <span className="min-w-0 truncate">{label(reference.episode)} · {reference.shot_id}</span>
      <Button variant="ghost" size="icon-xs" disabled={disabled} aria-label={t("shot_reference_clear")}
        onClick={() => patch({ shot_reference: null })}><X /></Button>
      {!linked?.image && <span role="status" className="text-warn">
        {linkedStatus ?? t(linked ? "workflow:problem_shot_reference_image_missing" : "workflow:problem_shot_reference_missing")}
      </span>}
    </div>}
  </>;
}
