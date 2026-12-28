export interface MediaEvaluation {
  score: number;
  confidence: number | null;
  auto_selected: boolean;
  low_confidence?: boolean;
  rubric_version?: number;
  input_mode?: string | null;
  model?: string | null;
  coverage?: Record<string, string> | null;
}

export type EvaluationFlag = { resource_type: string; version: number } & (
  | { evaluation_state: "pending" }
  | (MediaEvaluation & { evaluation_state?: never })
);

export type ShotEvaluation = EvaluationFlag & { resource_type: "storyboards" | "videos" | "reference_videos" };

declare module "@/api/types" {
  interface VersionInfo {
    evaluation?: MediaEvaluation;
    evaluation_state?: "pending";
  }
}
