import { useCallback, useMemo } from "react";
import { normalizeScriptFile, shouldLoadEpisodeScript, useProjectsStore } from "@/stores/projects-store";
import { matchesEpisodeItemSearch } from "@/utils/episode-item";
import { useStudio, useStudioProject } from "../studio-context";
import { useStudioStore } from "../studio-store";
import { identity, kindOf, rows, textFor, type Kind, type Shot } from "../script/content";

/**
 * 分镜阶段的共用读模型：当前集的正式脚本行、修订号与本集的浏览状态。
 * 胶片条、全集网格、检查器与查看浮层都从这里取同一份镜头与选中，后续文稿检查器与改动提示也挂在这里。
 */
export type EpisodeScriptStatus = "loading" | "missing" | "ready" | "error";

export interface EpisodeScriptRead {
  status: EpisodeScriptStatus;
  kind: Kind;
  shots: ShotFacts[];
  file: string | null;
  /** 只在读到本集完整脚本时才有，所有写入都带这个编号。 */
  revision: number | null;
  retry?: () => void;
}

export interface ShotFacts {
  id: string;
  row: Shot;
  image: string | null;
  video: string | null;
  thumbnail: string | null;
  /** 旧联合图分到这一镜的来源；切分后仍保留。 */
  gridId: string | null;
  excerpt: string;
}

type MediaFields = { storyboard_image?: string | null; video_clip?: string | null; video_thumbnail?: string | null; grid_id?: string | null };

function assets(row: Shot): MediaFields | null {
  const media = row.generated_assets as MediaFields | null | undefined;
  return media ?? null;
}

export function shotFacts(row: Shot, kind: Kind): ShotFacts {
  const media = assets(row);
  const image = kind === "video_units" ? null : media?.storyboard_image || null;
  const video = media?.video_clip || null;
  return {
    id: identity(row, kind),
    row,
    image,
    video,
    thumbnail: image || media?.video_thumbnail || null,
    gridId: media?.grid_id || null,
    excerpt: textFor(row, kind).replace(/\s+/g, " ").trim(),
  };
}

/** 只读当前集投影，用户明确重试时才重新请求绑定的脚本。 */
export function useEpisodeScript(): EpisodeScriptRead {
  const { location } = useStudio();
  const project = useStudioProject();
  const episode = project?.episodes.find((entry) => entry.episode === location.episode);
  const file = normalizeScriptFile(episode?.script_file);
  const script = useProjectsStore((s) => (file ? s.currentScripts[file] : undefined));
  const active = useProjectsStore((s) => s.activeEpisodeScript);
  const activeStatus =
    active.projectName === location.project &&
    active.episode === location.episode &&
    (active.scriptFile === null || active.scriptFile === file)
      ? active.status
      : null;
  const revision = activeStatus === "ready" && active.scriptFile === file ? active.revision : null;
  const kind = project ? kindOf(project, script) : "segments";
  const shots = useMemo(() => rows(script, kind).map((row) => shotFacts(row, kind)), [script, kind]);
  const base = { kind, file, revision };
  if (!project || (!project.status && episode && episode.script_status === undefined)) {
    return { ...base, status: "loading", shots: [] };
  }
  // 无稿时，投影加载器会清空活动脚本，不会再发起脚本请求。
  if (!episode || !file || !shouldLoadEpisodeScript(episode)) return { ...base, status: "missing", shots: [] };
  if (activeStatus === "missing") return { ...base, status: "missing", shots: [] };
  if (activeStatus === "error") {
    return {
      ...base,
      status: "error",
      shots: [],
      retry: () => void useProjectsStore.getState().loadEpisodeScript(location.project, episode.episode, file),
    };
  }
  if (!script || script.episode !== location.episode) return { ...base, status: "loading", shots: [] };
  return { ...base, status: "ready", shots };
}

export function videoResource(kind: Kind) {
  return kind === "video_units" ? "reference_videos" : "videos";
}

export const SHOT_FILTERS = ["all", "no_image", "no_video", "has_video"] as const;
export type ShotFilter = (typeof SHOT_FILTERS)[number];

/** 本集浏览状态：写进 viewState，「返回原处」时随返回点一起恢复。 */
export interface ShotsView {
  query: string;
  filter: ShotFilter;
  grid: boolean;
  selecting: boolean;
  picked: string[];
  preview: "image" | "video";
  /** 查看浮层打开（展示当前选中镜头）。 */
  viewing: boolean;
}

const EMPTY_VIEW: ShotsView = { query: "", filter: "all", grid: false, selecting: false, picked: [], preview: "image", viewing: false };

export function shotsViewKey(episode: number | null) {
  return `shots.view:${episode}`;
}

export function useShotsView() {
  const { location, go } = useStudio();
  const key = shotsViewKey(location.episode);
  const stored = useStudioStore((s) => s.viewState[key] as ShotsView | undefined);
  const saved = stored ?? EMPTY_VIEW;
  // 审片只临时覆盖普通偏好，其他操作仍在原有浏览状态上增量更新。
  const view: ShotsView = location.review ? { ...saved, preview: "video" } : saved;
  const update = useCallback(
    (patch: Partial<ShotsView>) => {
      const store = useStudioStore.getState();
      const current = (store.viewState[key] as ShotsView | undefined) ?? EMPTY_VIEW;
      store.setViewState(key, { ...current, ...patch });
    },
    [key],
  );
  const selectPreview = (preview: ShotsView["preview"]) => {
    if (location.review) go({ ...location, review: undefined }, { replace: true });
    update({ preview });
  };
  return [view, update, selectPreview] as const;
}

export function isFiltered(view: Pick<ShotsView, "query" | "filter">) {
  return view.filter !== "all" || view.query.trim() !== "";
}

export function matchesShot(shot: ShotFacts, view: Pick<ShotsView, "query" | "filter">) {
  if (view.filter === "no_image" && shot.image) return false;
  if (view.filter === "no_video" && shot.video) return false;
  if (view.filter === "has_video" && !shot.video) return false;
  return matchesEpisodeItemSearch(view.query, { id: shot.id, text: shot.excerpt });
}
