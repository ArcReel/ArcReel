import { MEMORY_FILE_PARAM, ROUTE_APP_STUDIO } from "@/app-routes";
import type { FocusTarget } from "@/types";
import { parseSeconds } from "@/utils/app-link";

/**
 * 新工作台的地址模型。地址是阶段、集、选中对象与打开会话的唯一来源，前进后退与深链都从这里恢复。
 *
 *   /app/studio                                   大厅
 *   /app/studio/:project                          进入项目：有分集时重定向到最近一集或首集脚本
 *   /app/studio/:project/source                  原文与分集
 *   /app/studio/:project/assets                  项目资产
 *   /app/studio/:project/episodes/:n/:stage       三阶段工作台
 *   /app/studio/:project/settings?tab=            项目设置（保留侧栏）
 *
 * 选中对象与会话放在查询参数：?shot= / ?asset=<type>:<id> / ?tl=&clip= / ?session=&approval=。
 */
export const STUDIO_STAGES = ["script", "shots", "edit"] as const;
export type StudioStage = (typeof STUDIO_STAGES)[number];

export const STUDIO_ASSET_TYPES = ["character", "scene", "prop", "product"] as const;
export type StudioAssetType = (typeof STUDIO_ASSET_TYPES)[number];

export type StudioSelection =
  | { kind: "shot"; shot_id: string }
  | { kind: "asset"; asset_type: StudioAssetType; asset_id: string }
  | { kind: "timeline"; timeline_id: string }
  | { kind: "clip"; timeline_id: string; clip_id: string };

export interface StudioLocation {
  project: string;
  view: "workbench" | "source" | "assets" | "materials" | "settings";
  legacyAssetEpisode?: number;
  /** null：项目还没有分集，或地址停在项目根等待重定向。 */
  episode: number | null;
  stage: StudioStage;
  selection: StudioSelection | null;
  /** 审片链接只随原目标和会话导航保留。 */
  review?: { target: string; time: string | null; video: boolean };
  /** 打开的 Agent 会话；非空即 Agent 面板展开。 */
  session: string | null;
  approvalId: string | null;
  settingsTab: string | null;
  memoryFile?: string;
}

const PARAM = {
  shot: "shot", asset: "asset", timeline: "tl", clip: "clip", session: "session", approval: "approval", tab: "tab",
  time: "t", preview: "preview",
} as const;

export function reviewTarget({ project, episode, stage, selection }: StudioLocation): string {
  return JSON.stringify([project, episode, stage, selection]);
}

/** 补全缺省或已失效的时间线仍是同一次审片。主动切换剪法时不继承原时间点。 */
export function completeTimeline(location: StudioLocation, timelineId: string): StudioLocation {
  const next: StudioLocation = { ...location, selection: { kind: "timeline", timeline_id: timelineId } };
  if (location.review) next.review = { ...location.review, target: reviewTarget(next) };
  return next;
}

function isStage(value: string | undefined): value is StudioStage {
  return STUDIO_STAGES.includes(value as StudioStage);
}

function isAssetType(value: string): value is StudioAssetType {
  return STUDIO_ASSET_TYPES.includes(value as StudioAssetType);
}

function safeDecode(value: string): string | null {
  try {
    return decodeURIComponent(value);
  } catch {
    return null;
  }
}

function parseSelection(query: URLSearchParams): StudioSelection | null {
  const shot = query.get(PARAM.shot);
  if (shot) return { kind: "shot", shot_id: shot };
  const asset = query.get(PARAM.asset);
  if (asset) {
    const split = asset.indexOf(":");
    const type = asset.slice(0, split);
    const id = asset.slice(split + 1);
    if (split > 0 && id && isAssetType(type)) return { kind: "asset", asset_type: type, asset_id: id };
  }
  const timeline = query.get(PARAM.timeline);
  if (timeline) {
    const clip = query.get(PARAM.clip);
    return clip ? { kind: "clip", timeline_id: timeline, clip_id: clip } : { kind: "timeline", timeline_id: timeline };
  }
  return null;
}

/** 解析 /app/studio/:project 之下的地址；不属于新工作台的地址返回 null。 */
export function parseStudioLocation(pathname: string, search: string): StudioLocation | null {
  const prefix = `${ROUTE_APP_STUDIO}/`;
  if (!pathname.toLowerCase().startsWith(prefix)) return null;
  const parts = pathname.slice(prefix.length).split("/").filter(Boolean);
  const project = parts[0] ? safeDecode(parts[0]) : null;
  if (!project) return null;
  const query = new URLSearchParams(search);
  const session = query.get(PARAM.session) || null;
  const base: StudioLocation = {
    project,
    view: "workbench",
    episode: null,
    stage: "script",
    selection: null,
    session,
    approvalId: session ? query.get(PARAM.approval) || null : null,
    settingsTab: null,
  };
  if (parts[1] === "settings" && parts.length === 2) {
    const settingsTab = query.get(PARAM.tab) || null;
    const memoryFile = settingsTab === "memory" && query.get(MEMORY_FILE_PARAM);
    return { ...base, view: "settings", settingsTab, ...(memoryFile && { memoryFile }) };
  }
  const parsed = parseSelection(query);
  const selection = parsed?.kind === "asset" ? parsed : null;
  if (parts[1] === "materials" && parts.length === 2) return { ...base, view: "materials" };
  if (parts[1] === "source" && parts.length === 2) return { ...base, view: "source" };
  if (parts[1] === "assets" && parts.length === 2) return { ...base, view: "assets", selection };
  if (parts[1] === "episodes") {
    const episode = Number(parts[2]);
    if (!Number.isInteger(episode) || episode <= 0 || parts.length > 4) return null;
    const stage = parts[3] ?? "script";
    if (stage === "assets") return { ...base, view: "assets", selection, legacyAssetEpisode: episode };
    if (!isStage(stage)) return null;
    const location: StudioLocation = { ...base, episode, stage, selection: parsed?.kind === "asset" ? null : parsed };
    const shot = stage === "shots" && location.selection?.kind === "shot";
    if (shot || stage === "edit") {
      const raw = query.get(PARAM.time);
      const time = parseSeconds(raw) === null ? null : raw;
      const video = shot && query.get(PARAM.preview) === "video";
      const clip = stage === "edit" && location.selection?.kind === "clip" && query.get(PARAM.preview) === "clip";
      if (video || clip || time !== null) location.review = { target: reviewTarget(location), time, video };
    }
    return location;
  }
  if (parts.length !== 1) return null;
  return base;
}

/** 生成绝对地址；parseStudioLocation(buildStudioPath(x)) 还原为同一位置。 */
export function buildStudioPath(location: StudioLocation): string {
  const root = `${ROUTE_APP_STUDIO}/${encodeURIComponent(location.project)}`;
  const query = new URLSearchParams();
  let path = root;
  if (location.view === "settings") {
    path = `${root}/settings`;
    if (location.settingsTab) query.set(PARAM.tab, location.settingsTab);
    if (location.settingsTab === "memory" && location.memoryFile) query.set(MEMORY_FILE_PARAM, location.memoryFile);
  } else {
    if (location.view !== "workbench") path = `${root}/${location.view}`;
    else if (location.episode !== null) path = `${root}/episodes/${location.episode}/${location.stage}`;
    const selection = location.selection;
    if (selection?.kind === "shot") query.set(PARAM.shot, selection.shot_id);
    if (selection?.kind === "asset") query.set(PARAM.asset, `${selection.asset_type}:${selection.asset_id}`);
    if (selection?.kind === "timeline" || selection?.kind === "clip") query.set(PARAM.timeline, selection.timeline_id);
    if (selection?.kind === "clip") query.set(PARAM.clip, selection.clip_id);
    const review = location.review;
    if (review && review.target === reviewTarget(location)) {
      if (review.video) query.set(PARAM.preview, "video");
      if (review.time !== null) query.set(PARAM.time, review.time);
      else if (selection?.kind === "clip") query.set(PARAM.preview, "clip");
    }
  }
  if (location.session) {
    query.set(PARAM.session, location.session);
    if (location.approvalId) query.set(PARAM.approval, location.approvalId);
  }
  const text = query.toString();
  return text ? `${path}?${text}` : path;
}

export function studioProjectPath(project: string): string {
  return `${ROUTE_APP_STUDIO}/${encodeURIComponent(project)}`;
}

/** 从项目页进入脚本，集内切换保留工作阶段。 */
export function switchEpisode(location: StudioLocation, episode: number): StudioLocation {
  return { ...location, view: "workbench", episode, stage: location.view === "workbench" ? location.stage : "script",
    selection: null, legacyAssetEpisode: undefined, review: undefined };
}

/** 切阶段：选中对象只在所属阶段内有效。 */
export function switchStage(location: StudioLocation, stage: StudioStage): StudioLocation {
  const keep =
    (stage === "shots" && location.selection?.kind === "shot") ||
    (stage === "edit" && (location.selection?.kind === "timeline" || location.selection?.kind === "clip"));
  return { ...location, view: "workbench", stage, selection: keep ? location.selection : null };
}

/**
 * 统一定位目标 → 新工作台位置。镜号只作显示，按稳定 ID 定位；会话与审批只打开会话，不改动当前阶段与对象。
 * 资产属于项目，无需加载任何一集。
 */
export function resolveStudioFocus(
  target: FocusTarget,
  current: StudioLocation,
): StudioLocation {
  const at = (episode: number | null, stage: StudioStage, selection: StudioSelection | null): StudioLocation => ({
    ...current,
    view: "workbench",
    settingsTab: null,
    episode,
    stage,
    selection,
  });
  switch (target.kind) {
    case "episode":
      return { ...switchEpisode(current, target.episode_id), selection: null };
    case "shot":
      return at(target.episode_id, "shots", { kind: "shot", shot_id: target.shot_id });
    case "asset":
      return { ...current, view: "assets", episode: null, stage: "script", selection: target, settingsTab: null, review: undefined };
    case "timeline":
      return at(target.episode_id, "edit", { kind: "timeline", timeline_id: target.timeline_id });
    case "clip":
      return at(target.episode_id, "edit", { kind: "clip", timeline_id: target.timeline_id, clip_id: target.clip_id });
    case "session":
    case "approval":
      return { ...current, session: target.session_id, approvalId: target.kind === "approval" ? target.approval_id : null };
  }
}

/** 仅切换 Agent 会话或审批时保留当前页面的草稿。 */
export function isSessionChange(location: StudioLocation, to: string) {
  const here = new URL(buildStudioPath(location), window.location.origin);
  const target = new URL(to, here);
  if (target.origin !== here.origin || target.pathname !== here.pathname) return false;
  for (const url of [here, target]) {
    url.searchParams.delete("session");
    url.searchParams.delete("approval");
    url.searchParams.sort();
  }
  return target.search === here.search;
}
