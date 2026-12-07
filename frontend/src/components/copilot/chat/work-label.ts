import type { TFunction } from "i18next";
import {
  Bot,
  Eye,
  FilePen,
  FilePlus,
  FileText,
  Film,
  FolderSearch,
  Globe,
  ListChecks,
  ListTree,
  MessageCircleQuestion,
  Search,
  Sparkles,
  SquareTerminal,
  Wrench,
  Zap,
  type LucideIcon,
} from "lucide-react";
import type { ContentBlock, EpisodeMeta, ItemLocation, TodoItem } from "@/types";
import { episodeDisplayName, episodeItemLabel, type ProjectScripts } from "@/utils/episode-display";
import { isLocatableItemId } from "@/utils/episode-item";
import { ARCREEL_TOOL_SUMMARIES } from "./arcreel-tool-summaries";


export type ToolInput = Record<string, unknown>;

export type WorkStatus = "running" | "ok" | "error" | "stopped";

export function isWorkBlock(block: ContentBlock): boolean {
  return (
    block.type === "tool_use" ||
    block.type === "tool_result" ||
    block.type === "thinking" ||
    block.type === "skill_invocation" ||
    block.type === "task_progress"
  );
}

export interface BlockSegment {
  work: boolean;
  items: Array<{ block: ContentBlock; index: number }>;
}

export function segmentWorkBlocks(blocks: ContentBlock[]): BlockSegment[] {
  const segments: BlockSegment[] = [];
  blocks.forEach((block, index) => {
    const work = isWorkBlock(block);
    const last = segments.at(-1);
    if (work && last?.work) last.items.push({ block, index });
    else segments.push({ work, items: [{ block, index }] });
  });
  return segments;
}

export function toolStatus(block: ContentBlock, sessionDone: boolean): WorkStatus {
  if (block.is_error) return "error";
  if (block.result !== undefined) return "ok";
  return sessionDone ? "stopped" : "running";
}

export type EpisodeRefs = readonly Pick<EpisodeMeta, "episode" | "title" | "script_file">[];

const SUMMARY_JOINER = " · ";
const MAX_LISTED = 3;
const MAX_FALLBACK_CHARS = 120;

function str(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.map(str).filter(Boolean) : [];
}

function fileName(path: string): string {
  return path.split("/").pop() ?? path;
}

const SUMMARY_ENUM_KEYS = {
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
    bgm: "tool_summary_timeline_view_bgm",
  },
  timeline_action: {
    create: "tool_summary_timeline_action_create",
    rename: "tool_summary_timeline_action_rename",
    restore_revision: "tool_summary_timeline_action_restore_revision",
    delete: "tool_summary_timeline_action_delete",
  },
  episode_action: {
    create: "tool_summary_episode_action_create",
    delete: "tool_summary_episode_action_delete",
    move: "tool_summary_episode_action_move",
    start_blank_script: "tool_summary_episode_action_start_blank_script",
  },
  cost_view: {
    estimate: "tool_summary_cost_view_estimate",
    usage: "tool_summary_cost_view_usage",
  },
  end_frame_action: {
    select: "tool_summary_end_frame_action_select",
    remove: "tool_summary_end_frame_action_remove",
  },
} as const;

export type SummaryEnumGroup = keyof typeof SUMMARY_ENUM_KEYS;
type SummaryEnumKey = {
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

export function createSummaryFormat(
  t: TFunction,
  episodes: EpisodeRefs,
  scripts: ProjectScripts = {},
  locations?: ReadonlyMap<string, ItemLocation>,
): SummaryFormat {
  const list = (value: unknown): string => {
    const names = strings(value);
    if (names.length === 0) return "";
    const listed = names.slice(0, MAX_LISTED).join(t("dashboard:tool_summary_separator"));
    if (names.length <= MAX_LISTED) return listed;
    return t("dashboard:tool_summary_more", { list: listed, total: names.length, rest: names.length - MAX_LISTED });
  };
  const episode = (value: unknown): string =>
    typeof value === "number" && Number.isInteger(value) ? episodeDisplayName(episodes, value, t) : "";
  const record = (value: unknown): Record<string, unknown> =>
    value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};

  return {
    text: str,
    enumLabel: (group, value) => {
      const token = str(value);
      const keys: Partial<Record<string, SummaryEnumKey>> = SUMMARY_ENUM_KEYS[group];
      const key = Object.hasOwn(keys, token) ? keys[token] : undefined;
      return key ? t(`dashboard:${key}`) : "";
    },
    path: (value) => str(value).split("/").slice(-2).join("/"),
    episode,
    script: (value) => {
      const name = fileName(str(value));
      if (!name) return "";
      const hit = episodes.find((entry) => fileName(entry.script_file) === name);
      return hit ? episode(hit.episode) : name;
    },
    item: (value) => {
      const id = str(value);
      return id ? episodeItemLabel(id, scripts, episodes, t, locations) : "";
    },
    items: (value) => {
      const ids = strings(value);
      if (ids.length === 0) return "";
      const labels = ids.map((id) => episodeItemLabel(id, scripts, episodes, t, locations));
      const prefixes = new Set(labels.map((label) => label.split(SUMMARY_JOINER)[0]));
      if (prefixes.size === 1 && labels.every((label) => label.includes(SUMMARY_JOINER))) {
        const [prefix] = prefixes;
        return `${prefix}${SUMMARY_JOINER}${list(labels.map((label) => label.slice(prefix.length + SUMMARY_JOINER.length)))}`;
      }
      return list(labels);
    },
    list,
    assetType: (value) => {
      const type = str(value);
      return type ? t(`dashboard:task_type_${type}`, { defaultValue: type }) : "";
    },
    quote: (value) => {
      const text = str(value);
      return text ? t("dashboard:tool_summary_quoted", { text }) : "";
    },
    arrow: (from, to) => (str(from) && str(to) ? `${str(from)} → ${str(to)}` : ""),
    revision: (value) => (typeof value === "number" ? t("dashboard:tool_summary_revision", { revision: value }) : ""),
    version: (value) => (typeof value === "number" ? t("dashboard:tool_summary_version", { version: value }) : ""),
    count: (key, value) => (Array.isArray(value) && value.length > 0 ? t(`dashboard:${key}`, { count: value.length }) : ""),
    projectFields: (input) => {
      if (input.overview != null) return t("dashboard:tool_summary_project_overview");
      if (input.settings != null) return t("dashboard:tool_summary_project_settings");
      return "";
    },
    record,
    field: (value, key) => (Array.isArray(value) ? value.map((entry) => record(entry)[key]) : []),
    join: (...parts) => parts.filter(Boolean).join(SUMMARY_JOINER),
  };
}

const ARCREEL_TOOL_PREFIX = /^mcp__arcreel__([a-z0-9_]+)$/;

const BUILTIN_TOOLS: Record<string, { key: string; icon: LucideIcon }> = {
  Read: { key: "tool_builtin_read", icon: FileText },
  Write: { key: "tool_builtin_write", icon: FilePlus },
  Edit: { key: "tool_builtin_edit", icon: FilePen },
  Bash: { key: "tool_builtin_bash", icon: SquareTerminal },
  BashOutput: { key: "tool_builtin_bash_output", icon: SquareTerminal },
  KillBash: { key: "tool_builtin_kill_bash", icon: SquareTerminal },
  Grep: { key: "tool_builtin_grep", icon: Search },
  Glob: { key: "tool_builtin_glob", icon: FolderSearch },
  WebSearch: { key: "tool_builtin_web_search", icon: Globe },
  WebFetch: { key: "tool_builtin_web_fetch", icon: Globe },
  TodoWrite: { key: "tool_builtin_todo_write", icon: ListChecks },
  TaskCreate: { key: "tool_builtin_task_create", icon: ListChecks },
  TaskUpdate: { key: "tool_builtin_task_update", icon: ListChecks },
  TaskList: { key: "tool_builtin_task_list", icon: ListChecks },
  TaskGet: { key: "tool_builtin_task_get", icon: ListChecks },
  AskUserQuestion: { key: "tool_builtin_ask_user_question", icon: MessageCircleQuestion },
};

function arcreelToolIcon(id: string): LucideIcon {
  if (id.startsWith("generate") || id.startsWith("edit_images")) return Sparkles;
  if (id.startsWith("inspect") || id.startsWith("get") || id.startsWith("list") || id.startsWith("read")) return Eye;
  if (id.includes("timeline") || id.includes("revision") || id.includes("final_cut") || id.includes("jianying")) return Film;
  if (id.includes("draft") || id.startsWith("patch") || id.startsWith("edit")) return FilePen;
  return Wrench;
}

function builtinSummary(name: string, input: ToolInput, t: TFunction, f: SummaryFormat): string | null {
  switch (name) {
    case "Read":
    case "Write":
    case "Edit":
      return f.path(input.file_path);
    case "Bash":
      return f.text(input.description) || f.text(input.command);
    case "Grep":
      return f.quote(input.pattern);
    case "Glob":
      return f.text(input.pattern);
    case "WebSearch":
      return f.text(input.query);
    case "WebFetch":
      return f.text(input.url);
    case "TodoWrite": {
      const todos = Array.isArray(input.todos) ? (input.todos as TodoItem[]) : [];
      const completed = todos.filter((todo) => todo.status === "completed").length;
      return todos.length > 0 ? t("dashboard:tool_summary_todo", { completed, total: todos.length }) : "";
    }
    case "TaskCreate":
      return (
        f.text(input.subject) ||
        f.text(input.title) ||
        f.text(input.activeForm) ||
        f.text(input.description)
      );
    case "TaskUpdate": {
      const taskId = f.text(input.taskId);
      return f.join(
        f.text(input.subject) || f.text(input.activeForm),
        f.enumLabel("task_status", input.status) || f.text(input.status),
        taskId ? `#${taskId}` : "",
      );
    }
    case "TaskGet": {
      const taskId = f.text(input.taskId);
      return taskId ? `#${taskId}` : "";
    }
    case "TaskList":
      return "";
    case "AskUserQuestion":
      return f.join(...f.field(input.questions, "question").map(str));
    case "BashOutput":
    case "KillBash":
      return "";
    default:
      return null;
  }
}

function fallbackSummary(input: ToolInput): string {
  if (Object.keys(input).length === 0) return "";
  const json = JSON.stringify(input);
  return json.length > MAX_FALLBACK_CHARS ? `${json.slice(0, MAX_FALLBACK_CHARS)}…` : json;
}

export interface WorkLabel {
  name: string;
  summary: string;
  icon: LucideIcon;
}

export function extractToolItemIds(name: string, input: ToolInput | undefined): string[] {
  if (!input) return [];
  const arcreel = ARCREEL_TOOL_PREFIX.exec(name);
  if (!arcreel) return [];
  const summarize = ARCREEL_TOOL_SUMMARIES[arcreel[1]];
  if (!summarize) return [];
  const collected = new Set<string>();
  const addId = (id: string) => {
    if (isLocatableItemId(id)) collected.add(id);
  };
  const record = (value: unknown): Record<string, unknown> =>
    value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
  const collector: SummaryFormat = {
    text: () => "",
    enumLabel: () => "",
    path: () => "",
    episode: () => "",
    script: () => "",
    item: (value) => {
      const id = str(value);
      if (id) addId(id);
      return "";
    },
    items: (value) => {
      for (const id of strings(value)) addId(id);
      return "";
    },
    list: () => "",
    assetType: () => "",
    quote: () => "",
    arrow: () => "",
    revision: () => "",
    version: () => "",
    count: () => "",
    projectFields: () => "",
    record,
    field: (value, key) => (Array.isArray(value) ? value.map((entry) => record(entry)[key]) : []),
    join: () => "",
  };
  summarize(input, collector);
  return [...collected];
}

export function toolLabel(
  name: string,
  input: ToolInput | undefined,
  t: TFunction,
  episodes: EpisodeRefs,
  scripts: ProjectScripts = {},
  locations?: ReadonlyMap<string, ItemLocation>,
): WorkLabel {
  const args = input ?? {};
  const f = createSummaryFormat(t, episodes, scripts, locations);

  const arcreel = ARCREEL_TOOL_PREFIX.exec(name);
  if (arcreel) {
    const id = arcreel[1];
    const summarize = ARCREEL_TOOL_SUMMARIES[id];
    return {
      name: t(`dashboard:tool_name_${id}`, { defaultValue: id }),
      summary: summarize ? summarize(args, f) : fallbackSummary(args),
      icon: arcreelToolIcon(id),
    };
  }

  const builtin = BUILTIN_TOOLS[name];
  return {
    name: builtin ? t(`dashboard:${builtin.key}`) : name,
    summary: builtinSummary(name, args, t, f) ?? fallbackSummary(args),
    icon: builtin?.icon ?? Wrench,
  };
}

export const SUBAGENT_ICON = Bot;
export const SKILL_ICON = Zap;
export const BACKGROUND_TASK_ICON = ListTree;
export const TOOL_RESULT_ICON = Wrench;
