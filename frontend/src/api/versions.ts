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
