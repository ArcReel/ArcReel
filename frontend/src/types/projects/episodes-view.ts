export type SourceKind = "novel" | "screenplay";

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
}

export type WholeSource =
  | (EpisodeSource & { exhausted: false; source_file: string; offset: number })
  | { exhausted: true; text: string };
