import { describe, expect, it } from "vitest";
import { ApiRequestError } from "@/api/errors";
import {
  buildDraftSessionConfigArg,
  buildOptimisticBranchSession,
  buildOptimisticNewSession,
  configErrorDetail,
  createConfigRevisionTracker,
  defaultsResponseToConfig,
  getPendingApprovalFromEvent,
  getPendingQuestionFromEvent,
  isQueuedMessage,
  lastEntrySeq,
  mergeSessionMetaWithConfig,
  parseContextUsage,
  parseSessionStatus,
  sessionMetaToConfig,
} from "./protocol";

describe("assistant-session protocol (zero-mock pure projections)", () => {
  it("parses and clamps context usage snapshots and rejects malformed payloads", () => {
    expect(parseContextUsage(null)).toBeNull();
    expect(parseContextUsage({ source: "unknown", used_tokens: 10 })).toBeNull();
    expect(parseContextUsage({ source: "sdk_context_usage", used_tokens: -1 })).toBeNull();

    expect(
      parseContextUsage({
        source: "sdk_context_usage",
        model: " claude-sonnet ",
        used_tokens: 1234.6,
        max_tokens: 10000.2,
        percentage: 140,
        updated_at: "2026-12-09T00:00:00Z",
      }),
    ).toEqual({
      source: "sdk_context_usage",
      model: "claude-sonnet",
      used_tokens: 1235,
      max_tokens: 10000,
      percentage: 100,
      updated_at: "2026-12-09T00:00:00Z",
    });

    expect(
      parseContextUsage({
        source: "main_turn_fallback",
        used_tokens: 500,
        max_tokens: 0,
        percentage: 50,
      }),
    ).toEqual({
      source: "main_turn_fallback",
      model: null,
      used_tokens: 500,
      max_tokens: null,
      percentage: null,
      updated_at: null,
    });
  });

  it("projects session metadata and defaults responses into AgentSessionConfig", () => {
    const config = sessionMetaToConfig({
      source_kind: "provider",
      engine_kind: "claude",
      agent_id: 7,
      provider_id: "anthropic",
      credential_type: "builtin",
      credential_id: 3,
      wire_protocol: "anthropic",
      model: "claude-sonnet-4",
      reasoning_effort: "high",
      permission_mode: "approval-required",
      reasoning_efforts_known: true,
      allowed_reasoning_efforts: ["low", "high", "bogus"],
    });
    expect(config).toMatchObject({
      source_kind: "provider",
      engine_kind: "claude",
      agent_id: 7,
      provider_id: "anthropic",
      credential_type: "builtin",
      credential_id: 3,
      wire_protocol: "anthropic",
      model: "claude-sonnet-4",
      reasoning_effort: "high",
      permission_mode: "approval-required",
      allowed_reasoning_efforts: ["low", "high"],
      hide_reasoning_effort: false,
    });

    const hidden = sessionMetaToConfig({
      reasoning_efforts_known: true,
      allowed_reasoning_efforts: [],
    });
    expect(hidden.hide_reasoning_effort).toBe(true);
    expect(hidden.permission_mode).toBe("auto");

    const fromDefaults = defaultsResponseToConfig({
      source_kind: "direct",
      engine_kind: "codex",
      agent_id: 2,
      model: "gpt-5",
      reasoning_effort: "medium",
      permission_mode: "auto-accept-edits",
      reasoning_efforts_known: true,
      allowed_reasoning_efforts: ["medium"],
      hide_reasoning_effort: false,
    });
    expect(fromDefaults.permission_mode).toBe("auto-accept-edits");
    expect(fromDefaults.connection_missing).toBe(false);
    expect(fromDefaults.archived_readonly).toBe(false);
  });

  it("omits draft session config arg when only defaults are set, and includes explicit overrides", () => {
    expect(buildDraftSessionConfigArg(null)).toBeUndefined();
    expect(buildDraftSessionConfigArg(sessionMetaToConfig({}))).toBeUndefined();

    const custom = sessionMetaToConfig({
      source_kind: "provider",
      agent_id: 13,
      provider_id: "openai",
      model: "gpt-5",
      reasoning_effort: "high",
      permission_mode: "full-access",
    });
    expect(buildDraftSessionConfigArg(custom)).toEqual({
      agent_id: 13,
      model: "gpt-5",
      reasoning_effort: "high",
      permission_mode: "full-access",
    });
  });

  it("tracks config revisions monotonically within an epoch and resets on epoch change", () => {
    const tracker = createConfigRevisionTracker();
    expect(tracker.accept("epoch-1", 2)).toBe(true);
    expect(tracker.accept("epoch-1", 1)).toBe(false);
    expect(tracker.accept("epoch-1", 2)).toBe(true);
    expect(tracker.accept("epoch-2", 1)).toBe(true);
    expect(tracker.accept("epoch-2", 0)).toBe(false);
    expect(tracker.accept("epoch-1", 3)).toBe(false);
    tracker.reset();
    expect(tracker.accept("epoch-1", 0)).toBe(true);
    expect(tracker.accept("epoch-2", 0)).toBe(true);
  });

  it("builds optimistic new and branched session metadata and merges config updates", () => {
    const now = "2026-12-09T00:00:00Z";
    const created = buildOptimisticNewSession("demo", "s-new", "   ", null, "Image message", now);
    expect(created).toMatchObject({
      id: "s-new",
      project_name: "demo",
      title: "Image message",
      status: "running",
      permission_mode: "auto",
      created_at: now,
    });

    const origin = { ...created, id: "s-1", title: "第一集", created_at: "2026-01-01T00:00:00Z" };
    const rewritten = buildOptimisticBranchSession("demo", "s-2", origin, null, true, now);
    expect(rewritten.created_at).toBe("2026-01-01T00:00:00Z");
    const summarized = buildOptimisticBranchSession("demo", "s-3", origin, null, false, now);
    expect(summarized.created_at).toBe(now);

    const nextConfig = sessionMetaToConfig({ model: "claude-opus", permission_mode: "approval-required" });
    const merged = mergeSessionMetaWithConfig(origin, nextConfig, null, true);
    expect(merged.model).toBe("claude-opus");
    expect(merged.permission_mode).toBe("approval-required");
    expect(merged.context_usage).toBeNull();
  });

  it("extracts diagnostic details and validates SSE event payloads", () => {
    expect(configErrorDetail(new Error("plain"))).toBeNull();
    expect(configErrorDetail(new ApiRequestError("fail", undefined, 502, { raw_detail: "  SDK boom  " }))).toBe(
      "SDK boom",
    );

    expect(isQueuedMessage({ id: "m1", content: [], state: "queued" })).toBe(true);
    expect(isQueuedMessage({ id: "m1", content: "bad", state: "queued" })).toBe(false);

    expect(parseSessionStatus("running")).toBe("running");
    expect(parseSessionStatus("completed")).toBe("completed");
    expect(parseSessionStatus("bogus")).toBeNull();
    expect(parseSessionStatus(42)).toBeNull();

    expect(
      getPendingQuestionFromEvent({
        question_id: "q1",
        questions: [
          {
            header: "Shot",
            question: "Pick one?",
            options: [{ label: "A", description: "First" }],
            multiSelect: true,
          },
        ],
      }),
    ).toEqual({
      question_id: "q1",
      questions: [
        {
          header: "Shot",
          question: "Pick one?",
          options: [{ label: "A", description: "First" }],
          multiSelect: true,
        },
      ],
    });
    expect(
      getPendingQuestionFromEvent({
        question_id: "q-free",
        questions: [{ question: "What should the title be?", header: "Title" }],
      }),
    ).toEqual({
      question_id: "q-free",
      questions: [
        {
          header: "Title",
          question: "What should the title be?",
          options: [],
          multiSelect: false,
        },
      ],
    });
    expect(getPendingQuestionFromEvent({ question_id: "q1", questions: [{ question: 123, options: [] }] })).toBeNull();
    expect(
      getPendingQuestionFromEvent({ question_id: "q1", questions: [{ question: "Bad options", options: "yes" }] }),
    ).toBeNull();
    expect(
      getPendingQuestionFromEvent({
        question_id: "q1",
        questions: [{ question: "Bad option", options: [{ description: "no label" }] }],
      }),
    ).toBeNull();
    expect(getPendingQuestionFromEvent({ question_id: "q1" })).toBeNull();

    expect(getPendingApprovalFromEvent({ approval_id: "a1", tool_name: "Bash" })).toMatchObject({
      approval_id: "a1",
      tool_name: "Bash",
      category: "generic",
    });
    expect(getPendingApprovalFromEvent({ approval_id: "a1" })).toBeNull();

    expect(lastEntrySeq([])).toBe(-1);
    expect(lastEntrySeq([{ seq: 0, type: "user", content: [] }, { seq: 4, type: "assistant", content: [] }])).toBe(4);
  });

  it("保留分镜图审批中的出图方式，拒绝非批量联合图及错用出图方式的估算", () => {
    const request = { action: "storyboard", scope: "batch", storyboard_method: "grid", episode_id: 1, unit_ids: ["E1S01"] };
    const read = (estimate_request: object, tool_name = "submit_generation") =>
      getPendingApprovalFromEvent({ approval_id: "a1", tool_name, estimate_request })?.estimate_request;
    expect(read(request)).toEqual(request);
    const grid = { ...request, force: true, target: "storyboards", count: 2 };
    expect(read(grid)).toEqual(grid);
    expect(read({ ...grid, count: 9 })).toBeNull();
    const single = { ...request, scope: "single", storyboard_method: "single" };
    expect(read(single)).toEqual(single);
    for (const invalid of [{ scope: "single" }, { action: "video" }, { storyboard_method: "other" }]) {
      expect(read({ ...request, ...invalid })).toBeNull();
    }
  });

  it("preserves draft and upgrade estimates and rejects invalid source versions", () => {
    const read = (estimate_request: object) =>
      getPendingApprovalFromEvent({ approval_id: "a1", tool_name: "submit_generation", estimate_request })?.estimate_request;
    const draft = { scope: "batch", action: "video", target: "videos", episode_id: 1, draft: true, force: false };
    const upgrade = { scope: "batch", action: "video_upgrade", target: "video_upgrades", episode_id: 1, force: false };
    const selected = { ...upgrade, source_versions: { E1S01: 2 } };
    expect(read(draft)).toEqual(draft);
    expect(read(upgrade)).toEqual(upgrade);
    expect(read(selected)).toEqual(selected);
    expect(read({ ...upgrade, source_versions: { E1S01: 0 } })).toBeNull();
    expect(read({ ...upgrade, draft: true })).toBeNull();
    expect(read({ ...draft, source_versions: {} })).toBeNull();
  });

  it.each(["free_image", "free_video", "image_edits"])("accepts single %s estimates without unit_ids", (action) => {
    const request = {
      scope: "single", action, target: action, force: false,
      ...(action === "image_edits" ? { resource_type: "character", edits: [{ id: "hero", instruction: "red" }] } : { prompt: "cat" }),
    };
    const event = { approval_id: "a1", tool_name: "submit_generation", estimate_request: request };
    expect(getPendingApprovalFromEvent(event)?.estimate_request).toEqual(request);
    expect(getPendingApprovalFromEvent({ ...event, estimate_request: { ...request, unit_ids: ["id"] } })?.estimate_request).toBeNull();
  });

  it("keeps the approved export selection and rejects invalid restrictions", () => {
    const estimate_request = { action: "video", scope: "export", timeline_id: "tl-one", revision: 2, unit_ids: ["E1S01"] };
    const event = { approval_id: "a1", tool_name: "submit_generation", estimate_request };
    expect(getPendingApprovalFromEvent(event)?.estimate_request).toEqual(estimate_request);
    for (const invalid of [{ unit_ids: [] }, { revision: 0 }, { force: true }]) {
      expect(getPendingApprovalFromEvent({ ...event, estimate_request: { ...estimate_request, ...invalid } })?.estimate_request).toBeNull();
    }
  });

  it("accepts image_edits approval estimate requests with force=false and force=true without unit_ids", () => {
    const base = {
      scope: "batch",
      action: "image_edits",
      target: "image_edits",
      resource_type: "character",
      edits: [{ id: "小林", instruction: "改成红发" }],
    };
    const read = (estimate_request: object) =>
      getPendingApprovalFromEvent({ approval_id: "a1", tool_name: "submit_generation", estimate_request })?.estimate_request;
    expect(read({ ...base, force: false })).toEqual({ ...base, force: false });
    expect(read({ ...base, force: true })).toEqual({ ...base, force: true });
    expect(read({ ...base, edits: [] })).toBeNull();
    expect(read({ scope: "batch", action: "storyboard", episode_id: 1, force: true })).toBeNull();
  });
});
