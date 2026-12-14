import type { NarrationSegment, ProjectData, TaskItem, WorkspaceEpisodeSummary, WorkspaceResponse } from "@/types";


export function makeTask(overrides: Partial<TaskItem> = {}): TaskItem {
  return {
    task_id: "t1",
    project_name: "proj",
    task_type: "reference_video",
    media_type: "video",
    resource_id: "E1U1",
    resource_type: null,
    script_file: null,
    payload: {},
    status: "queued",
    result: null,
    error_message: null,
    cancelled_by: null,
    provider_id: null,
    provider_job_id: null,
    source: "webui",
    queued_at: "2026-04-20T00:00:00Z",
    started_at: null,
    finished_at: null,
    updated_at: "2026-04-20T00:00:00Z",
    ...overrides,
  };
}

export function makeNarrationSegment(overrides: Partial<NarrationSegment> = {}): NarrationSegment {
  return {
    segment_id: "E1S01",
    episode: 1,
    duration_seconds: 8,
    segment_break: false,
    novel_text: "旁白正文",
    characters_in_segment: [],
    scenes: [],
    props: [],
    image_prompt: "雨夜街道",
    video_prompt: "撑伞走过",
    ...overrides,
  };
}

export function makeWorkspaceResponse(
  project: ProjectData,
  asset_fingerprints?: Record<string, number>,
): WorkspaceResponse {
  const status = project.status;
  const episodes: WorkspaceEpisodeSummary[] = (project.episodes ?? []).map((ep) => ({
    episode: ep.episode,
    script_status: ep.script_status ?? "none",
    status: ep.status ?? "draft",
    item_count: ep.item_count ?? 0,
    duration_seconds: ep.duration_seconds ?? 0,
    needs_replan: ep.needs_replan ?? 0,
    videos: ep.videos ?? { total: 0, available: 0 },
    storyboards: ep.storyboards ?? { total: 0, available: 0 },
  }));
  return {
    project,
    summary: {
      currency: "registered",
      needs_repair: status?.needs_repair ?? false,
      repair_reason: status?.repair_reason ?? null,
      assets: status?.assets ?? {},
      episodes_summary: status?.episodes_summary ?? {
        total: episodes.length,
        scripted: episodes.filter((e) => e.script_status === "generated").length,
        in_production: episodes.filter((e) => e.status === "in_production").length,
        completed: episodes.filter((e) => e.status === "completed").length,
      },
      source_remaining: status?.source_remaining ?? false,
      episodes,
    },
    ...(asset_fingerprints !== undefined ? { asset_fingerprints } : {}),
  };
}
