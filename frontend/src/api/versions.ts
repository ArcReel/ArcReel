import type { ShotEvaluation } from "@/types/media-evaluation";
import { apiTransport } from "./transport";

export function shotEvaluations(project: string, episode: number, signal: AbortSignal) {
  return apiTransport.request<Record<string, ShotEvaluation[]>>(
    `/projects/${encodeURIComponent(project)}/episodes/${episode}/media-evaluations`, { signal },
  );
}

export function dismissEvaluation(project: string, id: string, flag: ShotEvaluation) {
  return apiTransport.request(
    `/projects/${encodeURIComponent(project)}/versions/${flag.resource_type}/${encodeURIComponent(id)}/evaluation/${flag.version}/dismiss`,
    { method: "POST" },
  );
}
