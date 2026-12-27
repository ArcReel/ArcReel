import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Scissors, TriangleAlert } from "lucide-react";
import { projectsApi } from "@/api/projects";
import { trimRescue } from "@/api/edit-timelines";
import { dismissEvaluation } from "@/api/versions";
import { Button } from "@/components/ui/button";
import { useAppStore } from "@/stores/app-store";
import type { EditTimelineReadout, EditTimelineSummary } from "@/types/edit-timeline";
import type { MediaEvaluation, ShotEvaluation } from "@/types/media-evaluation";
import { errMsg } from "@/utils/async";
import { EvaluationTags } from "../shared/CandidateVersions";
import { useStudio } from "../studio-context";

export function ShotEvaluationNotice({ project, episode, id, flag, disabled, setBusy, refresh }: {
  project: string; episode: number; id: string; flag: ShotEvaluation & MediaEvaluation;
  disabled: boolean; setBusy: (value: boolean) => void; refresh?: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const { go, location } = useStudio();
  const [timelines, setTimelines] = useState<EditTimelineSummary[]>();
  const [attempt, setAttempt] = useState(0);
  const [loadFailed, setLoadFailed] = useState(false);
  const [choice, choose] = useState("");
  const [read, setRead] = useState<EditTimelineReadout>();
  const out = flag.verdict === "trim_recoverable" ? flag.recommended_out_sec : null;
  const timeline = timelines?.length === 1 ? timelines[0] : timelines?.find(item => item.id === choice);
  const toast = useAppStore(s => s.pushToast);
  function reload() {
    setLoadFailed(false);
    setRead(undefined);
    setTimelines(undefined);
    setAttempt(n => n + 1);
  }
  useEffect(() => {
    if (!out) return;
    const controller = new AbortController();
    void projectsApi.listEditTimelines(project, episode, { signal: controller.signal }).then(({ timelines }) => {
      if (!controller.signal.aborted) setTimelines(timelines);
    }).catch(error => {
      if (controller.signal.aborted) return;
      setLoadFailed(true);
      toast(errMsg(error), "error");
    });
    return () => controller.abort();
  }, [project, episode, out, toast, attempt]);
  useEffect(() => {
    if (!timeline) return;
    const controller = new AbortController();
    void projectsApi.getEditTimeline(project, timeline.id, { signal: controller.signal }).then(value => {
      if (!controller.signal.aborted) setRead(value);
    }).catch(error => {
      if (controller.signal.aborted) return;
      setLoadFailed(true);
      toast(errMsg(error), "error");
    });
    return () => controller.abort();
  }, [project, timeline, toast]);
  const clips = read?.timeline.id === timeline?.id ? read?.clips.filter(c => c.unit_id === id) : undefined;
  const matchesVersion = !!clips?.length && clips.every(c => c.video_version === flag.version && c.video_resource_type === flag.resource_type);
  const splitTail = !!out && matchesVersion && clips.some(c => (c.trim?.source_in ?? 0) >= out);
  const tightened = !!out && matchesVersion && clips.every(c => (c.trim?.source_out ?? c.source_duration ?? Infinity) <= out);
  const actionable = !!out && matchesVersion && !splitTail && clips.some(c => (c.trim?.source_out ?? c.source_duration ?? 0) > out);
  async function apply(trim: boolean) {
    if (disabled) return;
    setBusy(true);
    try {
      if (trim && timeline && read && actionable) {
        await trimRescue(project, { ...timeline, revision: read.revision }, id, flag);
        toast(t("eval_trimmed", { seconds: out }), "success");
      } else if (!trim) {
        await dismissEvaluation(project, id, flag);
      }
      refresh?.();
    } catch (error) {
      toast(errMsg(error), "error");
    } finally {
      if (trim) reload();
      setBusy(false);
    }
  }
  return <div className="@container mb-1.5 min-w-0 rounded-lg bg-warn/10 p-2 text-xs">
    <div className="flex min-w-0 flex-wrap items-center gap-1.5">
      <TriangleAlert className="size-3.5 text-warn" aria-hidden />v{flag.version} · <EvaluationTags evaluation={flag} />
      <Button className="ml-auto" size="xs" variant="ghost" disabled={disabled}
        onClick={() => void apply(false)}>{t("eval_dismiss")}</Button>
    </div>
    {out && <div className="mt-1 flex min-w-0 flex-col flex-wrap gap-1.5 @[300px]:flex-row @[300px]:items-center">
      {timelines && timelines.length > 1 && <select aria-label={t("eval_timeline")}
        className="w-full min-w-0 max-w-full rounded-lg bg-background p-1.5 @[300px]:flex-1"
        value={timeline?.id ?? ""} disabled={disabled} onChange={event => { choose(event.target.value); setRead(undefined); setLoadFailed(false); }}>
        <option value="">{t("eval_timeline")}</option>
        {timelines.map(item => <option key={item.id} value={item.id}>{item.name} · r{item.revision}</option>)}
      </select>}
      {loadFailed && <Button size="xs" variant="link" disabled={disabled} onClick={reload}>{t("common:retry")}</Button>}
      {splitTail && <span>{t("eval_split_tail")}</span>}
      {timeline && !loadFailed && !splitTail && (tightened
        ? <span className="wrap-anywhere">{t("eval_tightened", { name: timeline.name })}</span>
        : <Button className="h-auto w-full max-w-full py-1.5 whitespace-normal wrap-anywhere @[300px]:w-auto" variant="secondary" size="sm"
            disabled={disabled || !actionable} onClick={() => void apply(true)}><Scissors />
            {t("eval_trim", { name: timeline.name, seconds: out })}</Button>)}
      {timelines?.length === 0 && <>
        <span>{t("eval_no_timeline")}</span>
        <Button size="xs" variant="link" onClick={() => go({ ...location, episode, stage: "edit", selection: null })}>{t("eval_open_edit")}</Button>
      </>}
    </div>}
  </div>;
}
