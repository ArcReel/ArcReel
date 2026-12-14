import { ApiRequestError } from "@/api";
import type { AttachedImage } from "@/hooks/useImageAttachments";
import type {
  AgentSessionConfig,
  AgentSessionDefaultsResponse,
  ContextUsageSnapshot,
  EngineCapabilities,
  GenerationEstimateRequest,
  PendingApproval,
  PendingQuestion,
  PermissionMode,
  QueuedMessage,
  SessionMeta,
  SessionStatus,
  TimelineEntry,
} from "@/types";
import { ALL_PERMISSION_MODES, GENERATION_ASSET_TYPES } from "@/types";
import { ALL_REASONING_EFFORTS, type ReasoningEffort } from "@/types/system/system";
import { tryParseJson } from "@/utils/json";
import { safeLocalStorageGet, safeLocalStorageSet } from "@/utils/storage";

const VALID_SESSION_STATUSES: ReadonlySet<SessionStatus> = new Set([
  "idle",
  "running",
  "completed",
  "error",
  "interrupted",
]);

export const TERMINAL_SESSION_STATUSES: ReadonlySet<SessionStatus> = new Set(["completed", "error", "interrupted"]);

export function parseSessionStatus(value: unknown): SessionStatus | null {
  if (typeof value !== "string") return null;
  return VALID_SESSION_STATUSES.has(value as SessionStatus) ? (value as SessionStatus) : null;
}

const LAST_SESSION_KEY = "arcreel:lastSessionByProject";

export function configErrorDetail(error: unknown): string | null {
  if (!(error instanceof ApiRequestError)) return null;
  const detail = error.detail;
  const candidates =
    detail && typeof detail === "object"
      ? ["raw_detail" in detail && detail.raw_detail, "diagnostic" in detail && detail.diagnostic, error.diagnostic]
      : [error.diagnostic];
  for (const candidate of candidates) {
    if (typeof candidate === "string" && candidate.trim()) return candidate.trim();
  }
  return null;
}

export function parseAllowedEfforts(raw: unknown): ReasoningEffort[] {
  if (!Array.isArray(raw)) return [...ALL_REASONING_EFFORTS];
  return raw.filter(
    (v): v is ReasoningEffort => typeof v === "string" && (ALL_REASONING_EFFORTS as readonly string[]).includes(v),
  );
}

export function parseReasoningEffort(raw: unknown): ReasoningEffort | null {
  if (typeof raw === "string" && (ALL_REASONING_EFFORTS as readonly string[]).includes(raw)) {
    return raw as ReasoningEffort;
  }
  return null;
}

export function parseContextUsage(raw: unknown): ContextUsageSnapshot | null {
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as Record<string, unknown>;
  const source = obj.source;
  if (source !== "sdk_context_usage" && source !== "main_turn_fallback") return null;
  const used = obj.used_tokens;
  if (typeof used !== "number" || !Number.isFinite(used) || used < 0) return null;
  const maxRaw = obj.max_tokens;
  const maxTokens =
    typeof maxRaw === "number" && Number.isFinite(maxRaw) && maxRaw > 0 ? Math.round(maxRaw) : null;
  const pctRaw = obj.percentage;
  const percentage =
    maxTokens !== null && typeof pctRaw === "number" && Number.isFinite(pctRaw) && pctRaw >= 0
      ? Math.min(100, pctRaw)
      : null;
  return {
    source,
    model: typeof obj.model === "string" && obj.model.trim() ? obj.model.trim() : null,
    used_tokens: Math.round(used),
    max_tokens: maxTokens,
    percentage,
    updated_at: typeof obj.updated_at === "string" ? obj.updated_at : null,
  };
}

export function parsePermissionMode(raw: unknown): PermissionMode {
  if (typeof raw === "string" && (ALL_PERMISSION_MODES as readonly string[]).includes(raw)) {
    return raw as PermissionMode;
  }
  return "auto";
}

export function sessionMetaToConfig(meta: Record<string, unknown>): AgentSessionConfig {
  const known = Boolean(meta.reasoning_efforts_known);
  const allowed = Array.isArray(meta.allowed_reasoning_efforts)
    ? parseAllowedEfforts(meta.allowed_reasoning_efforts)
    : [...ALL_REASONING_EFFORTS];
  return {
    source_kind: meta.source_kind === "provider" || meta.source_kind === "direct" ? meta.source_kind : undefined,
    engine_kind: typeof meta.engine_kind === "string" ? meta.engine_kind : undefined,
    connection_id: typeof meta.connection_id === "number" ? meta.connection_id : null,
    provider_id: typeof meta.provider_id === "string" && meta.provider_id.trim() ? meta.provider_id : null,
    credential_type:
      meta.credential_type === "builtin" || meta.credential_type === "custom" ? meta.credential_type : null,
    credential_id: typeof meta.credential_id === "number" ? meta.credential_id : null,
    wire_protocol:
      meta.wire_protocol === "anthropic" ||
      meta.wire_protocol === "openai_responses" ||
      meta.wire_protocol === "openai_chat" ||
      meta.wire_protocol === "gemini"
        ? meta.wire_protocol
        : null,
    model: typeof meta.model === "string" && meta.model.trim() ? meta.model : null,
    reasoning_effort: parseReasoningEffort(meta.reasoning_effort),
    permission_mode: parsePermissionMode(meta.permission_mode),
    permission_fallback_reason: typeof meta.permission_fallback_reason === "string" ? meta.permission_fallback_reason : null,
    connection_missing: Boolean(meta.connection_missing),
    account_changed: Boolean(meta.account_changed),
    archived_readonly: Boolean(meta.archived_readonly),
    capabilities:
      meta.capabilities && typeof meta.capabilities === "object"
        ? (meta.capabilities as EngineCapabilities)
        : null,
    reasoning_efforts_known: known,
    allowed_reasoning_efforts: allowed,
    hide_reasoning_effort:
      typeof meta.hide_reasoning_effort === "boolean"
        ? meta.hide_reasoning_effort
        : known && allowed.length === 0,
  };
}

export function defaultsResponseToConfig(res: AgentSessionDefaultsResponse): AgentSessionConfig {
  return {
    source_kind: res.source_kind,
    engine_kind: res.engine_kind ?? undefined,
    connection_id: res.connection_id,
    provider_id: res.provider_id ?? null,
    credential_type: res.credential_type ?? null,
    credential_id: res.credential_id ?? null,
    wire_protocol: res.wire_protocol ?? null,
    model: res.model,
    reasoning_effort: res.reasoning_effort,
    permission_mode: parsePermissionMode(res.permission_mode),
    permission_fallback_reason: res.permission_fallback_reason,
    connection_missing: false,
    account_changed: false,
    archived_readonly: false,
    capabilities: res.capabilities ?? null,
    reasoning_efforts_known: res.reasoning_efforts_known,
    allowed_reasoning_efforts: res.allowed_reasoning_efforts,
    hide_reasoning_effort: res.hide_reasoning_effort,
  };
}

export function mergeSessionMetaWithConfig(
  existing: SessionMeta,
  next: AgentSessionConfig,
  contextUsage?: ContextUsageSnapshot | null,
  hasContextUsageField = false,
): SessionMeta {
  return {
    ...existing,
    source_kind: next.source_kind ?? existing.source_kind,
    engine_kind: next.engine_kind ?? existing.engine_kind,
    connection_id: next.connection_id,
    provider_id: next.provider_id,
    credential_type: next.credential_type,
    credential_id: next.credential_id,
    wire_protocol: next.wire_protocol,
    model: next.model,
    reasoning_effort: next.reasoning_effort,
    permission_mode: next.permission_mode,
    permission_fallback_reason: next.permission_fallback_reason,
    connection_missing: next.connection_missing,
    account_changed: next.account_changed,
    archived_readonly: next.archived_readonly,
    capabilities: next.capabilities,
    reasoning_efforts_known: next.reasoning_efforts_known,
    allowed_reasoning_efforts: next.allowed_reasoning_efforts,
    hide_reasoning_effort: next.hide_reasoning_effort,
    ...(hasContextUsageField ? { context_usage: contextUsage ?? null } : {}),
  };
}

export function buildDraftSessionConfigArg(draftConfig: AgentSessionConfig | null) {
  if (
    !draftConfig ||
    (draftConfig.source_kind === undefined &&
      draftConfig.connection_id === null &&
      !draftConfig.provider_id &&
      draftConfig.model === null &&
      draftConfig.reasoning_effort === null &&
      draftConfig.permission_mode === "auto")
  ) {
    return undefined;
  }
  return {
    ...(draftConfig.source_kind ? { source_kind: draftConfig.source_kind } : {}),
    ...(draftConfig.connection_id !== null ? { connection_id: draftConfig.connection_id } : {}),
    ...(draftConfig.provider_id ? { provider_id: draftConfig.provider_id } : {}),
    ...(draftConfig.wire_protocol ? { wire_protocol: draftConfig.wire_protocol } : {}),
    ...(draftConfig.engine_kind ? { engine_kind: draftConfig.engine_kind } : {}),
    model: draftConfig.model,
    reasoning_effort: draftConfig.reasoning_effort,
    ...(draftConfig.permission_fallback_reason ? {} : { permission_mode: draftConfig.permission_mode }),
  };
}

export function toImagePayloads(images?: AttachedImage[]) {
  return images?.map((img) => ({
    data: img.dataUrl.split(",")[1] ?? "",
    media_type: img.mimeType,
  }));
}

export function buildOptimisticNewSession(
  projectName: string,
  sessionId: string,
  content: string,
  draftConfig: AgentSessionConfig | null,
  imageFallbackTitle: string,
  now = new Date().toISOString(),
): SessionMeta {
  return {
    id: sessionId,
    project_name: projectName,
    title: content.trim().slice(0, 30) || imageFallbackTitle,
    status: "running",
    source_kind: draftConfig?.source_kind,
    engine_kind: draftConfig?.engine_kind,
    connection_id: draftConfig?.connection_id ?? null,
    provider_id: draftConfig?.provider_id ?? null,
    credential_type: draftConfig?.credential_type ?? null,
    credential_id: draftConfig?.credential_id ?? null,
    wire_protocol: draftConfig?.wire_protocol ?? null,
    model: draftConfig?.model ?? null,
    reasoning_effort: draftConfig?.reasoning_effort ?? null,
    permission_mode: draftConfig?.permission_mode ?? "auto",
    connection_missing: false,
    account_changed: false,
    archived_readonly: false,
    created_at: now,
    updated_at: now,
  };
}

export function buildOptimisticBranchSession(
  projectName: string,
  newSessionId: string,
  origin: SessionMeta | undefined,
  sessionConfig: AgentSessionConfig | null,
  preserveCreatedAt: boolean,
  now = new Date().toISOString(),
): SessionMeta {
  return {
    id: newSessionId,
    project_name: projectName,
    title: origin?.title ?? "",
    status: "running",
    source_kind: origin?.source_kind ?? sessionConfig?.source_kind,
    engine_kind: origin?.engine_kind ?? sessionConfig?.engine_kind,
    connection_id: origin?.connection_id ?? sessionConfig?.connection_id ?? null,
    provider_id: origin?.provider_id ?? sessionConfig?.provider_id ?? null,
    credential_type: origin?.credential_type ?? sessionConfig?.credential_type ?? null,
    credential_id: origin?.credential_id ?? sessionConfig?.credential_id ?? null,
    wire_protocol: origin?.wire_protocol ?? sessionConfig?.wire_protocol ?? null,
    model: origin?.model ?? sessionConfig?.model ?? null,
    reasoning_effort: origin?.reasoning_effort ?? sessionConfig?.reasoning_effort ?? null,
    permission_mode: origin?.permission_mode ?? sessionConfig?.permission_mode ?? "auto",
    created_at: preserveCreatedAt ? (origin?.created_at ?? now) : now,
    updated_at: now,
  };
}

export function lastEntrySeq(entries: TimelineEntry[]): number {
  return entries.length > 0 ? entries[entries.length - 1].seq : -1;
}

export function deletingKey(projectName: string, sessionId: string): string {
  return `${projectName}\n${sessionId}`;
}

export function isQueuedMessage(value: unknown): value is QueuedMessage {
  if (typeof value !== "object" || value === null) return false;
  const message = value as Record<string, unknown>;
  return typeof message.id === "string" && Array.isArray(message.content) && typeof message.state === "string";
}

function parseQuestionOption(raw: unknown): { label: string; description: string } | null {
  if (typeof raw !== "object" || raw === null) return null;
  const option = raw as Record<string, unknown>;
  if (typeof option.label !== "string") return null;
  return {
    label: option.label,
    description: typeof option.description === "string" ? option.description : "",
  };
}

function parsePendingQuestionItem(raw: unknown): PendingQuestion["questions"][number] | null {
  if (typeof raw !== "object" || raw === null) return null;
  const item = raw as Record<string, unknown>;
  if (typeof item.question !== "string") return null;
  const options: Array<{ label: string; description: string }> = [];
  if (item.options !== undefined && item.options !== null) {
    if (!Array.isArray(item.options)) return null;
    for (const rawOption of item.options) {
      const parsedOption = parseQuestionOption(rawOption);
      if (!parsedOption) return null;
      options.push(parsedOption);
    }
  }
  return {
    header: typeof item.header === "string" ? item.header : undefined,
    question: item.question,
    options,
    multiSelect: item.multiSelect === true,
  };
}

export function getPendingQuestionFromEvent(payload: Record<string, unknown>): PendingQuestion | null {
  if (!(typeof payload.question_id === "string" && Array.isArray(payload.questions))) {
    return null;
  }
  const questions: PendingQuestion["questions"] = [];
  for (const rawItem of payload.questions) {
    const parsedItem = parsePendingQuestionItem(rawItem);
    if (!parsedItem) return null;
    questions.push(parsedItem);
  }
  return {
    question_id: payload.question_id,
    questions,
  };
}

function isPositiveInteger(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

function isEstimateRequest(value: unknown): value is GenerationEstimateRequest {
  if (!isRecord(value)) return false;
  const {
    scope, action, episode_id: episode, unit_ids: ids, timeline_id: timeline, revision, force, asset_type: asset,
    storyboard_method: method, confirmed_request_duration_seconds: duration, confirmed_request_durations: durations, ...extra
  } = value;
  if (Object.keys(extra).length || (force !== undefined && typeof force !== "boolean")) return false;
  if (episode !== undefined && !isPositiveInteger(episode)) return false;
  if (ids !== undefined) {
    if (!Array.isArray(ids) || !ids.length || !ids.every((id) => typeof id === "string" && id.trim())) return false;
  } else if (force) return false;

  if (method !== undefined) {
    if (action !== "storyboard" || (method !== "single" && method !== "grid")) return false;
    if (method === "grid" && scope !== "batch") return false;
  }
  if (duration !== undefined && (action !== "video" || !isPositiveInteger(duration))) return false;
  if (durations !== undefined) {
    if (action !== "video" || !isRecord(durations) || !Object.values(durations).every(isPositiveInteger)) return false;
  }
  if (asset !== undefined) {
    if (action !== "asset" || episode || ids || !GENERATION_ASSET_TYPES.some((type) => type === asset)) return false;
  }
  if (scope === "export") {
    return action === "video" && !episode && !force && typeof timeline === "string" && timeline.trim().length > 0
      && (revision === undefined || isPositiveInteger(revision));
  }
  if (timeline !== undefined || revision !== undefined || (scope !== "batch" && scope !== "single")) return false;
  if (scope === "single" && ids?.length !== 1) return false;
  return action === "asset" || ((action === "storyboard" || action === "video") && episode !== undefined);
}

function approvalEstimate(tool: string, value: unknown): PendingApproval["estimate_request"] {
  if (!/^(?:mcp__arcreel__|mcp_arcreel_)?generate_grid$/.test(tool)) {
    return isEstimateRequest(value) ? value : null;
  }
  if (!isRecord(value)) return null;
  // 旧会话只有工具名和通用宫格请求。只为该工具补上整批估算标记。
  const { approval_tool: source = "generate_grid", ...request } = value;
  if (source !== "generate_grid" || !isEstimateRequest(request) || request.action !== "storyboard"
    || request.storyboard_method !== "grid" || !!request.force !== !!request.unit_ids) return null;
  return { ...request, approval_tool: source };
}

export function getPendingApprovalFromEvent(payload: Record<string, unknown>): PendingApproval | null {
  if (typeof payload.approval_id !== "string" || typeof payload.tool_name !== "string") {
    return null;
  }
  return {
    approval_id: payload.approval_id,
    delegated_session_id: typeof payload.delegated_session_id === "string" ? payload.delegated_session_id : null,
    parent_tool_use_id: typeof payload.parent_tool_use_id === "string" ? payload.parent_tool_use_id : null,
    session_id: typeof payload.session_id === "string" ? payload.session_id : "",
    category: (typeof payload.category === "string" ? payload.category : "generic") as PendingApproval["category"],
    tool_name: payload.tool_name,
    title: typeof payload.title === "string" ? payload.title : undefined,
    description: typeof payload.description === "string" ? payload.description : undefined,
    tool_input:
      payload.tool_input && typeof payload.tool_input === "object"
        ? (payload.tool_input as Record<string, unknown>)
        : undefined,
    blocked_path: typeof payload.blocked_path === "string" ? payload.blocked_path : null,
    decision_reason: typeof payload.decision_reason === "string" ? payload.decision_reason : null,
    tool_use_id: typeof payload.tool_use_id === "string" ? payload.tool_use_id : null,
    created_at: typeof payload.created_at === "string" ? payload.created_at : undefined,
    estimate_request: approvalEstimate(payload.tool_name, payload.estimate_request),
  };
}

function readLastSessionMap(): Record<string, unknown> {
  const raw = safeLocalStorageGet(LAST_SESSION_KEY);
  if (!raw) return {};
  const parsed = tryParseJson(raw);
  if (!parsed.ok || !parsed.value || typeof parsed.value !== "object" || Array.isArray(parsed.value)) {
    return {};
  }
  return parsed.value as Record<string, unknown>;
}

export function getLastSessionId(projectName: string): string | null {
  const value = readLastSessionMap()[projectName];
  return typeof value === "string" ? value : null;
}

export function saveLastSessionId(projectName: string, sessionId: string): void {
  const map = readLastSessionMap();
  map[projectName] = sessionId;
  safeLocalStorageSet(LAST_SESSION_KEY, JSON.stringify(map));
}

export interface ConfigRevisionTracker {
  accept: (epoch: string | null, revision: number) => boolean;
  reset: () => void;
}

export function createConfigRevisionTracker(): ConfigRevisionTracker {
  let applied: { epoch: string | null; revision: number } = { epoch: null, revision: 0 };
  return {
    accept(epoch, revision) {
      if (epoch !== null && applied.epoch !== null && epoch !== applied.epoch) {
        applied = { epoch, revision };
        return true;
      }
      if (revision < applied.revision) return false;
      applied = { epoch: epoch ?? applied.epoch, revision };
      return true;
    },
    reset() {
      applied = { epoch: null, revision: 0 };
    },
  };
}
