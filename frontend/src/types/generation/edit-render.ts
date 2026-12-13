
import type { SingleTaskSubmission } from "./task";
import type { EditTimelineIssue, TimelineNarration } from "../edit-timeline";

export type RenderArtifactStatus = "current" | "stale" | "missing" | "blocked";

export type StoryboardFormat = "images" | "pdf" | "animatic";
export type RenderKind = "final_cut" | "jianying_draft" | StoryboardFormat;

export type SubtitleMode = "burned_subtitles" | "no_subtitles";

export type RenderDownload = { version: number } & (
  | { kind: "final_cut"; narration: TimelineNarration; subtitles: SubtitleMode }
  | { kind: "jianying_draft"; narration: TimelineNarration; draft_path: string; jianying_version: JianyingVersion }
  | { kind: StoryboardFormat; revision: number | null }
);

export interface RenderOptions {
  revision?: number;
  narration: TimelineNarration;
  subtitles: SubtitleMode;
}

export type JianyingVersion = "5" | "6";

export type EditTimelineIssueRef = Pick<EditTimelineIssue, "code" | "severity" | "applies_to" | "unit_id">;

interface RenderArtifactStatusBase {
  episode: number;
  timeline_id: string;
  status: RenderArtifactStatus;
  artifact_path: string;
  version: number | null;
  rendered_at: string | null;
}

export interface FinalCutStatus extends RenderArtifactStatusBase {
  narration: TimelineNarration;
  subtitles: SubtitleMode;
  download_url: string | null;
}

export interface JianyingDraftStatus extends RenderArtifactStatusBase {
  narration: TimelineNarration;
}

export interface StoryboardExportStatus extends RenderArtifactStatusBase {
  /** 实际文件所属修订。未生成或旧登记未记录时为空。 */
  revision: number | null;
  missing: string[];
}

export interface RenderSubmission extends SingleTaskSubmission {
  artifact_path: string;
}
