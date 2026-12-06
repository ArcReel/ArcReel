import type { ProjectStatus, ProjectSummary } from "@/types";

export type ProjectState = "repair" | "not_started" | "in_progress" | "source_remaining" | "completed";

export type LobbyFilter = "all" | "in_progress" | "not_started" | "completed" | "repair";
export const LOBBY_FILTERS = [
  "all",
  "in_progress",
  "not_started",
  "completed",
  "repair",
] as const satisfies readonly LobbyFilter[];

export function asProjectStatus(s: ProjectSummary["status"]): ProjectStatus | null {
  return s && "episodes_summary" in s ? (s as ProjectStatus) : null;
}

export function projectState(status: ProjectStatus | null): ProjectState {
  if (status?.needs_repair) return "repair";
  const episodes = status?.episodes_summary;
  if (!episodes || episodes.total === 0) return "not_started";
  if (episodes.completed < episodes.total) return "in_progress";
  return status.source_remaining ? "source_remaining" : "completed";
}

export function matchesFilter(state: ProjectState, filter: LobbyFilter): boolean {
  if (filter === "all") return true;
  if (filter === "in_progress") return state === "in_progress" || state === "source_remaining";
  return state === filter;
}

export function completedRatio(status: ProjectStatus | null): number {
  const episodes = status?.episodes_summary;
  if (!episodes || episodes.total === 0) return 0;
  return Math.min(episodes.completed, episodes.total) / episodes.total;
}
