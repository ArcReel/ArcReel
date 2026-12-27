import type { EvaluationFlag, ShotEvaluation } from "@/types/media-evaluation";
import { apiTransport } from "./transport";

export function shotEvaluations(project: string, episode: number, signal: AbortSignal) {
  return apiTransport.request<Record<string, ShotEvaluation[]>>(
    `/projects/${encodeURIComponent(project)}/episodes/${episode}/media-evaluations`, { signal },
  );
}

export function assetEvaluations(project: string, signal: AbortSignal) {
  return apiTransport.request<Record<string, EvaluationFlag[]>>(
    `/projects/${encodeURIComponent(project)}/asset-evaluations`, { signal },
  );
}

export function dismissEvaluation(project: string, id: string, flag: EvaluationFlag) {
  const target = flag.resource_type === "character_derivatives"
    ? `character-derivative/${id.split("/").map(encodeURIComponent).join("/")}`
    : `${flag.resource_type}/${encodeURIComponent(id)}`;
  return apiTransport.request(
    `/projects/${encodeURIComponent(project)}/versions/${target}/evaluation/${flag.version}/dismiss`,
    { method: "POST" },
  );
}
