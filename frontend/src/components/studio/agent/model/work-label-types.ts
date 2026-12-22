export type ToolInput = Record<string, unknown>;

export const SUMMARY_ENUM_KEYS = {
  media_type: {
    image: "tool_summary_media_type_image",
    video: "tool_summary_media_type_video",
    grid: "tool_summary_media_type_grid",
    audio: "tool_summary_media_type_audio",
  },
  task_status: {
    pending: "tool_task_status_pending",
    in_progress: "tool_task_status_in_progress",
    completed: "tool_task_status_completed",
    deleted: "tool_task_status_deleted",
  },
  file_scope: {
    all: "tool_summary_file_scope_all",
    source: "tool_summary_file_scope_source",
  },
  provider_assets_view: {
    links: "tool_summary_provider_assets_view_links",
    library: "tool_summary_provider_assets_view_library",
  },
  timeline_view: {
    list: "tool_summary_timeline_view_list",
    detail: "tool_summary_timeline_view_detail",
    revisions: "tool_summary_timeline_view_revisions",
    materials: "edit_materials",
  },
  episode_action: {
    create: "tool_summary_episode_action_create",
    delete: "tool_summary_episode_action_delete",
    move: "tool_summary_episode_action_move",
    start_blank_script: "tool_summary_episode_action_start_blank_script",
  },
  cost_view: {
    summary: "tool_summary_cost_view_summary",
    usage: "tool_summary_cost_view_usage",
  },
  end_frame_action: {
    select: "tool_summary_end_frame_action_select",
    remove: "tool_summary_end_frame_action_remove",
  },
  export_format: {
    final_cut: "tool_summary_export_final_cut",
    jianying_draft: "tool_summary_export_jianying_draft",
  },
  provider_link_action: {
    recheck: "tool_summary_provider_link_recheck",
    release: "tool_summary_provider_link_release",
  },
  generation_action: {
    storyboards: "tool_summary_generation_action_storyboard",
    asset_sheets: "tool_summary_generation_action_asset",
    videos: "tool_summary_generation_action_video",
    reference_videos: "tool_summary_generation_action_video",
    timeline_missing_videos: "tool_summary_generation_action_video",
    storyboard: "tool_summary_generation_action_storyboard",
    asset: "tool_summary_generation_action_asset",
    video: "tool_summary_generation_action_video",
  },
  generation_scope: {
    single: "tool_summary_generation_scope_single",
    batch: "tool_summary_generation_scope_batch",
    export: "tool_summary_generation_scope_export",
  },
} as const;

export type SummaryEnumGroup = keyof typeof SUMMARY_ENUM_KEYS;
export type SummaryEnumKey = {
  [G in SummaryEnumGroup]: (typeof SUMMARY_ENUM_KEYS)[G][keyof (typeof SUMMARY_ENUM_KEYS)[G]];
}[SummaryEnumGroup];

export interface SummaryFormat {
  text: (value: unknown) => string;
  enumLabel: (group: SummaryEnumGroup, value: unknown) => string;
  path: (value: unknown) => string;
  episode: (value: unknown) => string;
  script: (value: unknown) => string;
  item: (value: unknown) => string;
  items: (value: unknown) => string;
  list: (value: unknown) => string;
  assetType: (value: unknown) => string;
  quote: (value: unknown) => string;
  arrow: (from: unknown, to: unknown) => string;
  revision: (value: unknown) => string;
  version: (value: unknown) => string;
  count: (key: "tool_summary_grids" | "tool_summary_operations", value: unknown) => string;
  projectFields: (input: ToolInput) => string;
  record: (value: unknown) => Record<string, unknown>;
  field: (value: unknown, key: string) => unknown[];
  join: (...parts: string[]) => string;
}
