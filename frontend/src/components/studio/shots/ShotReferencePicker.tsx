import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { ArrowLeft, Check } from "lucide-react";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { normalizeScriptFile, shouldLoadEpisodeScript, useProjectsStore } from "@/stores/projects-store";
import { episodeDisplayName } from "@/utils/episode-display";
import { kindOf, rows, type Shot } from "../script/content";
import { StudioSelect } from "../shared/StudioSelect";
import { useStudio, useStudioProject } from "../studio-context";
import { shotFacts, useShotRead, type ShotFacts } from "./episode-shots";

export function useReferenceShots(episode: number | null) {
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

export function ShotReferencePicker({ id, reference, previous, choose, disabled }: {
  id: string;
  reference: Shot["shot_reference"];
  previous?: ShotFacts;
  choose: (episode: number, shot_id: string) => void;
  disabled: boolean;
}) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const episodes = useStudioProject()?.episodes ?? [];
  const current = location.episode!;
  const [episode, setEpisode] = useState(reference?.episode ?? current);
  const choices = useReferenceShots(episode);
  const options = choices?.filter((shot) => episode !== current || shot.id !== id);
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);
  const status = choices === undefined ? t("studio_script_loading") : choices === null ? t("common:load_failed") : t("shot_reference_empty");

  return <>
    {previous && <Button size="sm" variant="ghost" disabled={disabled}
      className="w-full justify-start rounded-lg bg-muted/60 text-xs" onClick={() => choose(current, previous.id)}>
      <ArrowLeft aria-hidden />{t("shot_reference_previous")}{" "}
      <span className="ml-auto font-mono text-muted-foreground">{previous.id}</span>
    </Button>}
    <StudioSelect label={t("mat_episode")} value={String(episode)} onChange={(next) => setEpisode(Number(next))}
      className="w-full rounded-lg" disabled={disabled} options={episodes.map((e) => ({
        value: String(e.episode), label: episodeDisplayName(episodes, e.episode, t, true),
      }))} />
    <div className="max-h-64 overflow-y-auto overscroll-contain">
      {!options?.length && <p role="status" className="p-2 text-xs text-muted-foreground">{status}</p>}
      {options?.map((shot) => {
        const selected = reference?.episode === episode && reference.shot_id === shot.id;
        return <Button key={shot.id} variant="ghost" size="sm" disabled={disabled} aria-pressed={selected}
          className="h-9 w-full justify-start gap-2 px-2 text-xs aria-pressed:bg-primary/10"
          onClick={() => choose(episode, shot.id)}>
          {shot.image ? <img alt="" className="size-6 shrink-0 rounded object-cover"
            src={API.getFileUrl(location.project, shot.image, fingerprint(shot.image), { width: 160 })} />
            : <span aria-hidden className="size-6 shrink-0 rounded bg-muted" />}
          <span className="font-mono">{shot.id}</span>
          <span className="truncate text-muted-foreground">{shot.excerpt || shot.row.image_prompt}</span>
          {selected && <Check aria-hidden className="ml-auto size-3.5 text-primary" />}
        </Button>;
      })}
    </div>
  </>;
}
