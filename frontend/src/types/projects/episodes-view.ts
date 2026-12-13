export type SourceKind = "novel" | "screenplay";

export interface EpisodePlanningResponse {
  batch: { batch_id: string; members: { unit_id: string; task_id: string | null; deduped?: boolean }[] };
}

export interface StopEpisodePlanningResponse {
  cancelled: string[];
  running: string[];
}

export interface CreateEpisodeBody {
  after?: number | null;
  title?: string;
  hook?: string;
  source_text?: string | null;
  source_kind?: SourceKind | null;
}

export interface EpisodeDeletionImpact {
  episode: number;
  recoverable: boolean;
  revision: string;
  text?: string;
}

export type EpisodeDeletionResponse =
  | { status: "deleted"; impact: EpisodeDeletionImpact }
  | { status: "confirmation_required"; impact: EpisodeDeletionImpact & { text: string } };

export interface EpisodeSource {
  text: string;
  source_kind: SourceKind;
  revision: string;
  overview_error?: string;
}

export interface WholeSource extends EpisodeSource {
  source_file: string;
  offset: number;
}
