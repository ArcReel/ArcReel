import { useContext, useState } from "react";
import { useTranslation } from "react-i18next";
import { BookmarkPlus, FlaskConical } from "lucide-react";
import type { MediaEvaluation } from "@/types/media-evaluation";
import type { VersionInfo } from "@/api";
import { materialsApi } from "@/api/materials";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { Button } from "@/components/ui/button";
import { useAppStore } from "@/stores/app-store";
import type { FreeGenerationEstimateRequest, ReferenceInput } from "@/types/materials";
import { errMsg } from "@/utils/async";
import { StudioContext } from "../studio-context";
import { useStudioStore } from "../studio-store";

export function EvaluationTags({ evaluation }: { evaluation?: MediaEvaluation }) {
  const { t } = useTranslation("dashboard");
  if (!evaluation) return null;
  return <>
    {evaluation.auto_selected && <span className="rounded-md bg-primary/15 px-1.5 py-0.5 text-xs">{t("eval_auto_selected")}</span>}
    {!evaluation.dismissed && evaluation.verdict !== "pass" && evaluation.tags.map(tag => (
      <span key={tag} className="rounded-md bg-warn/15 px-1.5 py-0.5 text-xs text-warn">
        {tag === "dialogue_cutoff" ? t("eval_dialogue_cutoff") : tag === "tail_decay" ? t("eval_tail_decay") : t("eval_visual_defect")}
      </span>
    ))}
  </>;
}

export function groupedVersions(list: VersionInfo[]) {
  const groups = new Map<string | number, VersionInfo[]>();
  for (const item of list) {
    const key = item.candidate_group_id || item.version;
    const group = groups.get(key);
    if (group) group.push(item);
    else groups.set(key, [item]);
  }
  return Array.from(groups.values(), group => group.sort((a, b) =>
    (a.candidate_index ?? a.version) - (b.candidate_index ?? b.version)));
}

export function GroupHeading({ group, compare }: { group: VersionInfo[]; compare?: (id: string) => void }) {
  const { t } = useTranslation("dashboard");
  const id = group[0]?.candidate_group_id;
  const failed = group[0]?.candidate_failed_count;
  if (!id || (group.length < 2 && !failed)) return null;
  return <div className="flex max-w-xs flex-wrap items-center gap-1 text-xs">
    <strong>{t("candidate_group", { n: group.length })}</strong>
    {group.length > 1 && compare && <Button size="xs" variant="outline" onClick={() => compare(id)}>{t("candidate_compare")}</Button>}
    {!!failed && <span role="status" className="basis-full">{t("candidate_partial", { n: failed })}</span>}
  </div>;
}

function historicalDraft(info: VersionInfo, resource: string): FreeGenerationEstimateRequest {
  const p = info.generation_params;
  const model = p?.model || (info.execution_provider_id && info.execution_provider_model_id
    ? info.execution_provider_id + "/" + info.execution_provider_model_id : undefined);
  const video = resource === "videos" || resource === "reference_videos";
  const references = info.execution_provider_media?.filter(ref => ref.role !== "reference_audio")
    .map((ref): ReferenceInput => ({
      kind: "project_path", locator: ref.source_locator,
      role: ref.role === "start_image" ? "start_frame" : ref.role === "end_image" ? "end_frame" : "reference_image",
    }));
  return {
    media_type: video ? "video" : "image", prompt: info.generation_prompt || info.prompt || "",
    model, count: 1, aspect_ratio: p?.aspect_ratio || info.execution_aspect_ratio || info.aspect_ratio || "16:9",
    resolution: p?.resolution ?? info.execution_resolution ?? undefined,
    duration_seconds: p?.duration_seconds ?? info.execution_duration_seconds,
    generate_audio: p?.generate_audio ?? info.execution_generate_audio ?? undefined,
    reference_inputs: [...(p?.references ?? references ?? []), ...(info.reference_inputs ?? [])],
  };
}

export function VersionActions({ project, resource, id, info, compact }: {
  project: string; resource: string; id: string; info: VersionInfo; compact?: boolean;
}) {
  const { t } = useTranslation("dashboard");
  const studio = useContext(StudioContext);
  const confirmLeave = useConfirmLeave();
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true);
    const toast = useAppStore.getState().pushToast;
    try {
      await materialsApi.saveFromTarget(project, { resource_type: resource, resource_id: id, version: info.version });
      toast(t("candidate_saved"), "success");
    } catch (error) {
      toast(errMsg(error), "error");
    } finally {
      setBusy(false);
    }
  };
  const continueInMaterials = () => confirmLeave(() => {
    if (!studio) return;
    const draft = historicalDraft(info, resource);
    useStudioStore.setState({ materialDraft: { project, draft } });
    studio.go({ ...studio.location, view: "materials", selection: null, review: undefined });
  });
  const size = compact ? "icon-sm" : "xs";
  return <div className="flex flex-wrap items-center gap-1">
    {info.evaluation_state === "pending" && <span className="text-xs text-muted-foreground">{t("eval_pending")}</span>}
    {info.evaluation?.low_confidence && <span className="text-xs text-muted-foreground">{t("eval_uncertain")}</span>}
    <EvaluationTags evaluation={info.evaluation} />
    <Button size={size} variant="ghost" title={t("mat_save")} aria-label={t("mat_save") + " · v" + info.version}
      disabled={busy} onClick={() => void save()}><BookmarkPlus aria-hidden />{!compact && t("mat_save")}</Button>
    {studio && <Button size={size} variant="ghost" title={t("candidate_continue")} aria-label={t("candidate_continue") + " · v" + info.version}
      className="h-auto min-h-7 whitespace-normal" onClick={continueInMaterials}>
      <FlaskConical aria-hidden />{!compact && t("candidate_continue")}</Button>}
  </div>;
}
