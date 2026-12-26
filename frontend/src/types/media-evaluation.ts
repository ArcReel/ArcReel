export interface MediaEvaluation {
  verdict: "pass" | "trim_recoverable" | "defect";
  tags: string[];
  score: number | null;
  confidence: number | null;
  recommended_out_sec: number | null;
  auto_selected: boolean;
  dismissed: boolean;
}

export interface ShotEvaluation extends MediaEvaluation {
  resource_type: "storyboards" | "videos" | "reference_videos";
  version: number;
}

declare module "@/api/types" {
  interface VersionInfo {
    evaluation?: MediaEvaluation;
  }
}
