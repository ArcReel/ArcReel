import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Scissors, X } from "lucide-react";
import { projectsApi } from "@/api/projects";
import { trimRescue } from "@/api/edit-timelines";
import { dismissEvaluation } from "@/api/versions";
import { Button } from "@/components/ui/button";
import { useAppStore } from "@/stores/app-store";
import type { EditTimelineSummary } from "@/types/edit-timeline";
import type { ShotEvaluation } from "@/types/media-evaluation";
import { errMsg } from "@/utils/async";
import { EvaluationTags } from "../shared/CandidateVersions";

export function ShotEvaluationNotice({ project, episode, id, flag, disabled, refresh }: {
  project: string; episode: number; id: string; flag: ShotEvaluation; disabled: boolean; refresh?: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const [busy, setBusy] = useState(false);
  const [timelines, setTimelines] = useState<EditTimelineSummary[]>();
  const [attempt, retry] = useState(0);
  const [choice, choose] = useState("");
  const seconds = flag.verdict === "trim_recoverable" ? flag.recommended_out_sec?.toFixed(1) : null;
  const timeline = timelines?.find(item => item.id === choice) ?? timelines?.[0];
  const toast = useAppStore(s => s.pushToast);
  useEffect(() => {
    if (!seconds) return;
    const controller = new AbortController();
    void projectsApi.listEditTimelines(project, episode, { signal: controller.signal }).then(({ timelines }) => {
      if (!controller.signal.aborted) setTimelines([...timelines].sort((a, b) => b.updated_at.localeCompare(a.updated_at)));
    }).catch(error => { if (!controller.signal.aborted) toast(errMsg(error), "error"); });
    return () => controller.abort();
  }, [project, episode, seconds, toast, attempt]);
  async function apply(trim: boolean) {
    setBusy(true);
    try {
      if (trim && timeline) {
        await trimRescue(project, timeline, id, flag);
        toast(t("eval_trimmed", { seconds }), "success");
      } else {
        await dismissEvaluation(project, id, flag);
      }
      refresh?.();
    } catch (error) {
      if (trim) {
        setTimelines(undefined);
        retry(n => n + 1);
      }
      toast(errMsg(error), "error");
    } finally {
      setBusy(false);
    }
  }
  return <div className="mb-3 flex flex-wrap items-center gap-2 rounded-xl bg-warn/10 p-2 text-xs">
    <span>{t(flag.resource_type === "storyboards" ? "script_image_prompt" : "shots_preview_video")} · v{flag.version}</span>
    <EvaluationTags evaluation={flag} />
    <Button className="ml-auto" size="icon-sm" variant="ghost" aria-label={t("eval_dismiss")} title={t("eval_dismiss")}
      disabled={disabled || busy} onClick={() => void apply(false)}><X /></Button>
    {timelines && timelines.length > 1 && <select aria-label={t("eval_timeline")} className="w-full rounded-lg bg-background p-1.5"
      value={timeline?.id} onChange={event => choose(event.target.value)}>
      {timelines.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
    </select>}
    {seconds && timeline && <Button className="w-full" variant="secondary" size="sm" disabled={disabled || busy}
      onClick={() => void apply(true)}><Scissors />{t("eval_trim", { seconds })}</Button>}
    {seconds && timelines?.length === 0 && <p className="basis-full">{t("eval_no_timeline")}</p>}
  </div>;
}
