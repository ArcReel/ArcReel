// Project-scoped wire contract shared with lib/project/focus.py. Display numbers never identify an object.
export type FocusTarget = { version?: number | string | null } & (
  | { kind: "episode"; episode_id: number }
  | { kind: "shot"; episode_id: number; shot_id: string; shot_number?: string | null }
  | { kind: "asset"; asset_type: "character" | "scene" | "prop" | "product"; asset_id: string }
  | { kind: "timeline"; episode_id: number; timeline_id: string }
  | { kind: "clip"; episode_id: number; timeline_id: string; clip_id: string }
  | { kind: "session"; session_id: string }
  | { kind: "approval"; session_id: string; approval_id: string }
);

export type DraftRef = Extract<FocusTarget, { kind: "shot" | "asset" | "episode" }>;

export type ChangeSource =
  | { kind: "webui"; window_id?: string | null }
  | { kind: "agent"; session_id: string }
  | { kind: "mcp" }
  | { kind: "worker"; task_id?: string | null }
  | { kind: "unknown" };
