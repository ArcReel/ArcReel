import type { UsageAgentSessionRecord, UsageScopeKind } from "@/types";

export function scopeLabelKey(scope: UsageScopeKind) {
  if (scope === "global") return "usage_scope_global";
  if (scope === "endpoint_trial") return "usage_purpose_endpoint_trial";
  return "usage_project_untitled";
}

export function inputTokenBreakdown({
  input_tokens: input,
  cache_read_tokens: cacheRead,
  cache_write_5m_tokens: write5m,
  cache_write_1h_tokens: write1h,
}: Pick<UsageAgentSessionRecord, "input_tokens" | "cache_read_tokens" | "cache_write_5m_tokens" | "cache_write_1h_tokens">) {
  const cacheWrite = write5m === null && write1h === null ? null : (write5m ?? 0) + (write1h ?? 0);
  const uncachedInput = input === null ? null : Math.max(0, input - (cacheRead ?? 0) - (cacheWrite ?? 0));
  return { uncachedInput, cacheRead, cacheWrite, write5m, write1h };
}
