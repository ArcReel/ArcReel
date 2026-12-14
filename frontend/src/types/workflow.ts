export type NarrationDelivery = "post_production" | "use_tts";

export type BatchAdmissionDecision = "admitted" | "confirmation_required" | "blocked";

export interface AdmissionProblem {
  code: string;
  detail?: string | null;
  action?: string | null;
  params?: Record<string, unknown>;
  message?: string | null;
}

export interface VideoRequestCostQuote {
  amount: number | null;
  currency: string | null;
  provider_id: string;
  model_id: string;
  request_duration_seconds: number;
  unpriced_reason?: string | null;
}

export interface BatchAdmissionUnit {
  unit_id: string;
  admitted: boolean;
  withheld?: boolean;
  request_duration_seconds?: number | null;
  request_cost?: VideoRequestCostQuote | null;
  problems: AdmissionProblem[];
  projection?: unknown;
}

export interface BatchAdmissionTier {
  request_duration_seconds: number | null;
  unit_count: number;
  unit_ids: string[];
  cost_amount?: number | null;
  subscription_count?: number;
  api_equivalent_amount?: number | null;
  api_equivalent_currency?: string | null;
  cost_currency?: string | null;
  unpriced_count?: number;
}

export interface WorkflowAdmission {
  decision: BatchAdmissionDecision;
  operation: string;
  selection: "explicit" | "missing_only";
  units: BatchAdmissionUnit[];
  confirmation?: { tiers: BatchAdmissionTier[] } | null;
}

export interface WorkflowMigrationSkippedArtifact {
  kind: string;
  episode: number | null;
  resource_id: string;
  artifact_path: string;
  reason: string;
  category?: "unreadable" | "legacy_audio_basis" | null;
}

export type WorkflowMigrationAdjustmentCode =
  | "episode_source_canonicalized"
  | "episode_source_alias_preserved"
  | "history_conflict_preserved"
  | "source_original_preserved"
  | "source_unresolved"
  | "grid_per_batch"
  | "timeline_revisions_split"
  | "timeline_range_unknown"
  | "prompt_original_preserved"
  | "script_plan_discarded"
  | "retired_draft_trashed"
  | "draft_name_conflict_resolved"
  | "duplicate_episode_entry_removed"
  | "shared_script_binding_split"
  | "script_episode_corrected"
  | "script_binding_canonicalized"
  | "item_id_reassigned"
  | "duplicate_asset_removed"
  | "duplicate_asset_derivative_merged"
  | "duplicate_asset_references_rewritten"
  | "shared_reference_file_copied"
  | "missing_reference_preserved"
  | "placeholder_asset_added";

export interface WorkflowMigrationAdjustment {
  code: WorkflowMigrationAdjustmentCode;
  episode: number | null;
  file: string | null;
  backup: string | null;
  params: Record<string, string>;
}

export interface WorkflowMigrationReport {
  schema_version: 2;
  migrated_at: string;
  from_schema_version: number;
  to_schema_version: number;
  complete: boolean;
  registered: Record<string, number>;
  adjusted: WorkflowMigrationAdjustment[];
  skipped: WorkflowMigrationSkippedArtifact[];
  acknowledged_at: string | null;
}
