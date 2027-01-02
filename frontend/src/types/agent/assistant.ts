import type { AgentCredentialType, AgentSourceKind, AgentWireProtocol } from "./agent-connection";
import type { ReasoningEffort } from "../system/system";
import type { GenerationEstimateRequest } from "../generation/cost";

export type SessionStatus = "idle" | "running" | "completed" | "error" | "interrupted";

/** 驻留会话里等用户处理的事项，审批优先；面板关闭时侧栏据此显示「等你确认」。 */
export type SessionAttention = "approval" | "question";

export function isSessionStatus(value: unknown): value is SessionStatus {
  return value === "idle" || value === "running" || value === "completed" || value === "error" || value === "interrupted";
}

export function isSessionAttention(value: unknown): value is SessionAttention | null {
  return value === null || value === "approval" || value === "question";
}

export type PermissionMode = "approval-required" | "auto-accept-edits" | "auto" | "full-access";

export const ALL_PERMISSION_MODES: readonly PermissionMode[] = [
  "approval-required",
  "auto-accept-edits",
  "auto",
  "full-access",
] as const;

export type ApprovalCategory = "command" | "file_read" | "file_write" | "mcp_elicitation" | "generic"
  | "read_only" | "edit" | "generate" | "destructive";

export type ApprovalDecision =
  | "allow_once"
  | "allow_session"
  | "deny"
  | "deny_with_feedback";

export interface EngineCapabilities {
  engine_kind: string;
  native_auto?: boolean;
  supported_permission_modes: PermissionMode[];
  enforces_approval_required: boolean;
  supports_input_receipt: boolean;
  supports_steer: boolean;
  supports_interrupt: boolean;
  supports_cold_resume: boolean;
  supports_native_fork: boolean;
  supports_questions: boolean;
  supports_approvals: boolean;
  supports_hot_model_switch: boolean;
  supports_hot_effort_switch?: boolean;
  native_reasoning_efforts?: Partial<Record<ReasoningEffort, string>> | null;
  supports_context_usage: boolean;
  usage_reporting: "per_request" | "per_turn" | "unavailable";
  supports_account_limits: boolean;
  root_prohibits_full_access?: boolean;
}

export interface PendingApproval {
  approval_id: string;
  delegated_session_id?: string | null;
  parent_tool_use_id?: string | null;
  session_id: string;
  category: ApprovalCategory;
  tool_name: string;
  title?: string;
  description?: string;
  tool_input?: Record<string, unknown>;
  blocked_path?: string | null;
  decision_reason?: string | null;
  tool_use_id?: string | null;
  created_at?: string;
  /** 付费生成审批的报价请求，与 POST generation/estimate 同形；为空时价格显示未知。 */
  estimate_request?: GenerationEstimateRequest | null;
}

export type ContextUsageSource = "sdk_context_usage" | "main_turn_fallback";

export interface ContextUsageSnapshot {
  source: ContextUsageSource;
  model: string | null;
  used_tokens: number;
  max_tokens: number | null;
  percentage: number | null;
  updated_at?: string | null;
}

/** 会话的当前活动、上一轮结果与引擎进程状态相互独立。 */
export interface SessionRuntime {
  activity?: "running" | "waiting" | "idle";
  last_outcome?: "completed" | "error" | "interrupted" | null;
  process_status?: "resident" | "starting" | "detached";
}

export function sessionActivity(session: SessionRuntime & { status: SessionStatus; attention?: SessionAttention | null }) {
  return session.activity ?? (session.attention ? "waiting" : session.status === "running" ? "running" : "idle");
}

export function readSessionRuntime(data: Record<string, unknown>): SessionRuntime {
  const { activity, last_outcome, process_status } = data;
  const runtime: SessionRuntime = {};
  if (activity === "waiting" || activity === "running" || activity === "idle") runtime.activity = activity;
  if (last_outcome === null || last_outcome === "completed" || last_outcome === "error" || last_outcome === "interrupted") {
    runtime.last_outcome = last_outcome;
  }
  if (process_status === "resident" || process_status === "starting" || process_status === "detached") {
    runtime.process_status = process_status;
  }
  return runtime;
}

export interface ActiveAgentSession extends SessionRuntime {
  episode_id: number | null;
  id: string;
  project_name: string;
  title: string;
  status: SessionStatus;
  attention: SessionAttention | null;
  updated_at: string;
}

export interface ActiveAgentSessionsResponse {
  sessions: ActiveAgentSession[];
}

export interface SessionMeta extends SessionRuntime {
  episode_id?: number | null;
  id: string;
  project_name: string;
  title: string;
  status: SessionStatus;
  source_kind?: AgentSourceKind;
  engine_kind?: string;
  agent_id?: number | null;
  provider_id?: string | null;
  credential_type?: AgentCredentialType | null;
  credential_id?: number | null;
  wire_protocol?: AgentWireProtocol | null;
  engine_thread_id?: string | null;
  account_ref?: string | null;
  permission_mode?: PermissionMode;
  permission_fallback_reason?: string | null;
  archived_readonly?: boolean;
  migration_status?: string | null;
  model?: string | null;
  reasoning_effort?: ReasoningEffort | null;
  connection_missing?: boolean;
  account_changed?: boolean;
  capabilities?: EngineCapabilities | null;
  reasoning_efforts_known?: boolean;
  allowed_reasoning_efforts?: ReasoningEffort[];
  hide_reasoning_effort?: boolean;
  context_usage?: ContextUsageSnapshot | null;
  attention?: SessionAttention | null;
  created_at: string;
  updated_at: string;
}

export interface AgentSessionConfig {
  source_kind?: AgentSourceKind;
  engine_kind?: string;
  agent_id: number | null;
  provider_id?: string | null;
  credential_type?: AgentCredentialType | null;
  credential_id?: number | null;
  wire_protocol?: AgentWireProtocol | null;
  model: string | null;
  reasoning_effort: ReasoningEffort | null;
  permission_mode: PermissionMode;
  permission_fallback_reason?: string | null;
  connection_missing: boolean;
  account_changed: boolean;
  archived_readonly: boolean;
  capabilities: EngineCapabilities | null;
  reasoning_efforts_known: boolean;
  allowed_reasoning_efforts: ReasoningEffort[];
  hide_reasoning_effort: boolean;
}

export interface AgentSessionConfigPatch {
  agent_id?: number | null;
  model?: string | null;
  reasoning_effort?: ReasoningEffort;
  permission_mode?: PermissionMode;
}

export interface AgentSessionConfigSwitchResponse {
  session: SessionMeta;
  config_epoch?: string;
  config_revision: number;
  switch_mode: "hot" | "reconnect" | "noop";
  reasoning_efforts_known: boolean;
  allowed_reasoning_efforts: ReasoningEffort[];
  hide_reasoning_effort: boolean;
  reasoning_effort_reset: boolean;
  reasoning_effort_reset_from: ReasoningEffort | null;
}

export interface AgentSessionDefaultsResponse {
  source_kind?: AgentSourceKind;
  agent_id: number | null;
  provider_id?: string | null;
  credential_type?: AgentCredentialType | null;
  credential_id?: number | null;
  wire_protocol?: AgentWireProtocol | null;
  model: string | null;
  reasoning_effort: ReasoningEffort | null;
  permission_mode: PermissionMode;
  permission_fallback_reason?: string | null;
  engine_kind?: string | null;
  capabilities?: EngineCapabilities | null;
  reasoning_efforts_known: boolean;
  allowed_reasoning_efforts: ReasoningEffort[];
  hide_reasoning_effort: boolean;
  reasoning_effort_reset?: boolean;
  reasoning_effort_reset_from?: ReasoningEffort | null;
}

export interface ImagePayload {
  data: string;
  media_type: string;
}

export interface MediaAttachmentRef {
  attachment_id: string;
}

export interface MediaAttachment extends MediaAttachmentRef {
  kind: "audio" | "video";
  name: string;
  media_type: string;
  size_bytes: number;
  url: string;
  relative_path: string;
}

export type MessageAttachment = ImagePayload | MediaAttachmentRef;

export interface ContentBlock extends Partial<Omit<MediaAttachment, "kind">> {
  type:
    | "text"
    | "thinking"
    | "tool_use"
    | "tool_result"
    | "skill_invocation"
    | "task_progress"
    | "interrupt_notice"
    | "question_answer"
    | "agent_failure"
    | "compact_summary"
    | "wakeup_terminal_result"
    | "audio"
    | "video"
    | "delegated_task_report"
    | "image";
  text?: string;
  thinking?: string;
  id?: string;
  name?: string;
  input?: Record<string, unknown>;
  result?: string;
  is_error?: boolean;
  tool_use_id?: string;
  content?: string;
  skill_name?: string;
  skill_args?: string;
  sub_turns?: Turn[];
  task_info?: ContentBlock;
  title?: string;
  target_engine_kind?: string;
  target_model?: string;
  timestamp?: string;
  source?: { type: "base64"; media_type: string; data: string };
  task_id?: string;
  status?: string;
  description?: string;
  summary?: string;
  task_status?: string;
  timeout_seconds?: number;
  usage?: { total_tokens?: number; tool_uses?: number; duration_ms?: number };
  answers?: Record<string, string>;
  failure?: FailureObservation;
  delivery_id?: string;
  source_kind?: string;
  operation?: string;
  batch_id?: string | null;
  delegated_session_id?: string | null;
  reason?: string;
  terminal_payload?: Record<string, unknown>;
}

export interface FailureObservation {
  version: number;
  phase: "startup" | "turn";
  timestamp: string;
  project_name: string | null;
  session_id: string | null;
  summary: {
    key?: string;
    source: string;
    type: unknown;
    status?: unknown;
    message: string | null;
  };
  raw: Record<string, unknown>;
}

export interface Turn {
  type: "user" | "assistant" | "system";
  content: ContentBlock[];
  uuid?: string;
  timestamp?: string;
  subtype?: string;
}

export interface PendingQuestion {
  question_id: string;
  questions: Array<{
    header?: string;
    question: string;
    options: Array<{ label: string; description: string }>;
    multiSelect: boolean;
  }>;
}

export interface TimelineEntry {
  seq: number;
  type: "user" | "assistant" | "tool_result" | "system";
  content?: ContentBlock[] | string;
  structuredContent?: unknown;
  structured_content?: unknown;
  title?: string | null;
  target_engine_kind?: string | null;
  target_model?: string | null;
  uuid?: string;
  timestamp?: string;
  message_id?: string | null;
  parent_tool_use_id?: string;
  tool_use_id?: string | null;
  is_error?: boolean;
  subtype?: string;
  task_id?: string | null;
  description?: string;
  summary?: string | null;
  task_status?: string | null;
  timeout_seconds?: number | null;
  usage?: { total_tokens?: number; tool_uses?: number; duration_ms?: number } | null;
  skill_name?: string | null;
  skill_args?: string | null;
  answers?: Record<string, string> | null;
  failure?: FailureObservation;
  delivery_id?: string;
  source_kind?: string;
  operation?: string;
  batch_id?: string | null;
  delegated_session_id?: string | null;
  reason?: string;
  terminal_payload?: Record<string, unknown>;
}

export type QueuedMessageState = "queued" | "delivering" | "unknown" | "accepted";

export interface SkillReference {
  skill_id: string;
  start: number;
  end: number;
}

export interface QueuedMessage {
  skill_refs?: SkillReference[];
  skill_invalid?: boolean;
  id: string;
  content: ContentBlock[];
  timestamp?: string | null;
  state: QueuedMessageState;
  revision: number;
}

export type QueuedMessageAction = "send" | "delete" | { position: number } | { text: string; skill_refs?: SkillReference[]; images: ImagePayload[]; attachments?: MediaAttachmentRef[] };

export interface AcceptedMessageResponse {
  status: string;
  session_id: string;
  entry: TimelineEntry | null;
  queued_message: QueuedMessage | null;
}

export interface DraftState {
  message_id: string;
  parent_tool_use_id?: string | null;
  content: ContentBlock[];
  rev?: number;
  tool_json?: Record<number, string>;
}

export interface DraftDeltaPayload {
  message_id: string;
  parent_tool_use_id?: string | null;
  delta_type: "block_start" | "text_delta" | "thinking_delta" | "input_json_delta";
  block_index: number;
  rev: number;
  block?: ContentBlock;
  text?: string;
  thinking?: string;
  partial_json?: string;
}

export interface EntriesResponse {
  session_id: string;
  status: SessionStatus;
  entries: TimelineEntry[];
  draft: DraftState | null;
  draft_rev: number;
}

export interface SkillInfo {
  skill_id?: string;
  native_name?: string;
  native_scope?: string;
  user_only?: boolean;
  trigger?: string;
  kind?: "command" | "skill";
  argument_hint?: string;
  name: string;
  description: string;
  scope: "builtin" | "global" | "project" | "unmanaged" | "user" | "engine";
  title?: string;
  metadata?: { title?: string };
  short_description?: string;
  user_invocable?: boolean;
  source_type?: string;
  modified?: boolean;
  has_scripts?: boolean;
  path: string;
  icon?: string;
}

export interface TodoItem {
  content: string;
  activeForm: string;
  status: "pending" | "in_progress" | "completed";
}
