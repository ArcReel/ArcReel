export type SourceKind = "novel" | "screenplay";

export interface EpisodePlanningResponse {
  batch: { batch_id: string; members: { unit_id: string; task_id: string | null; deduped?: boolean }[] };
}

export interface StopEpisodePlanningResponse {
  cancelled: string[];
  running: string[];
}

export interface CreateEpisodeBody {
  if_empty?: boolean;
  after?: number | null;
  title?: string;
  hook?: string;
  source_kind?: SourceKind;
}

export interface EpisodeSource {
  text: string;
  source_kind: SourceKind;
  revision: string;
  overview_error?: string;
}

export type WholeSource =
  | (EpisodeSource & { exhausted: false; source_file: string; offset: number })
  | { exhausted: true; text: string };
