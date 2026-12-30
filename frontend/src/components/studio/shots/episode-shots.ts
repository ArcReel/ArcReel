import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { shotEvaluations } from "@/api/versions";
import type { ShotEvaluation } from "@/types/media-evaluation";
import { API } from "@/api";
import type { EpisodeShotStatusResponse, ShotArtifactStatus, TaskItem } from "@/types";
import { useLatestTasksByResource } from "@/stores/tasks-store";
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
  statusFailed?: boolean;
  retryStatus?: () => void;
}

export interface ShotFacts {
  id: string;
  row: Shot;
  image: string | null;
  video: string | null;
  thumbnail: string | null;
  excerpt: string;
  searchText: string;
  status?: ShotArtifactStatus;
  task?: TaskItem;
  flags?: ShotEvaluation[];
  reference: boolean;
}

type MediaFields = { storyboard_image?: string | null; video_clip?: string | null; video_thumbnail?: string | null };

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
    reference: kind === "video_units",
    row,
    image,
    video,
    thumbnail: image || media?.video_thumbnail || null,
    excerpt: (kind === "segments" ? row.novel_text ?? "" : textFor({ ...row, image_prompt: null }, kind)).replace(/\s+/g, " ").trim(),
    searchText: textFor(row, kind).replace(/\s+/g, " ").trim(),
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

export const ShotReadContext = createContext<EpisodeScriptRead | null>(null);

export function useShotRead() {
  const read = useContext(ShotReadContext);
  if (!read) throw new Error("Missing shot read provider");
  return read;
}

export function useShotEvaluations(project: string, episode: number | null, attempt = 0) {
  const snapshot = useProjectsStore((s) => s.projectSnapshotRevisions[project]);
  const revision = useProjectsStore((s) => s.activeEpisodeScript.revision);
  const [evaluations, setEvaluations] = useState<{ project: string; episode: number; data: Record<string, ShotEvaluation[]> }>();
  useEffect(() => {
    if (episode === null) return;
    const controller = new AbortController();
    void shotEvaluations(project, episode, controller.signal).then(data => {
      if (!controller.signal.aborted) setEvaluations({ project, episode, data });
    }).catch(() => {
      if (!controller.signal.aborted) setEvaluations(undefined);
    });
    return () => controller.abort();
  }, [project, episode, snapshot, revision, attempt]);
  return evaluations?.project === project && evaluations.episode === episode ? evaluations.data : undefined;
}

export function useEpisodeShotStatus(project: string, episode: number | null, enabled: boolean) {
  const snapshot = useProjectsStore((s) => s.projectSnapshotRevisions[project]);
  const revision = useProjectsStore((s) => s.activeEpisodeScript.revision);
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<
    | { project: string; episode: number; ok: true; data: EpisodeShotStatusResponse }
    | { project: string; episode: number; ok: false }
  >();
  const flags = useShotEvaluations(project, enabled ? episode : null, attempt);
  useEffect(() => {
    if (!enabled || episode === null) return;
    const controller = new AbortController();
    void API.getEpisodeShotStatus(project, episode, { signal: controller.signal })
      .then((data) => { if (!controller.signal.aborted) setResult({ project, episode, ok: true, data }); })
      .catch(() => { if (!controller.signal.aborted) setResult({ project, episode, ok: false }); });
    return () => controller.abort();
  }, [project, episode, enabled, snapshot, revision, attempt]);
  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  const matched = enabled && episode !== null && result?.project === project && result.episode === episode ? result : undefined;
  return {
    flags,
    shots: matched?.ok ? matched.data.shots : undefined,
    failed: matched ? !matched.ok : false,
    retry,
  };
}

export function useShotStageRead(inline = false): EpisodeScriptRead {
  const { location } = useStudio();
  const read = useEpisodeScript();
  const enabled = inline || location.stage === "shots";
  const status = useEpisodeShotStatus(location.project, location.episode, enabled && read.status === "ready");
  const images = useLatestTasksByResource(location.project, "storyboard");
  const videos = useLatestTasksByResource(location.project, read.kind === "video_units" ? "reference_video" : "video");
  const shots = useMemo(() => read.shots.map((shot) => {
    const tasks = [images.get(shot.id), videos.get(shot.id)].filter((task): task is TaskItem => !!task);
    const task = tasks.find((row) => row.status === "running") ?? tasks.find((row) => row.status === "queued")
      ?? tasks.sort((a, b) => b.updated_at.localeCompare(a.updated_at))[0];
    return { ...shot, status: status.shots?.[shot.id], flags: status.flags?.[shot.id], task };
  }), [read.shots, images, videos, status.shots, status.flags]);
  return enabled ? { ...read, shots, statusFailed: status.failed, retryStatus: status.retry } : read;
}

export const SHOT_FILTERS = ["all", "attention", "no_image", "no_video", "draft_video", "has_video"] as const;
export type ShotFilter = (typeof SHOT_FILTERS)[number];

/** 本集浏览状态：写进 viewState，「返回原处」时随返回点一起恢复。 */
export interface ShotsView {
  query: string;
  filter: ShotFilter;
  grid: boolean;
  selecting: boolean;
  picked: string[];
  preview: "image" | "video" | "compare";
  /** 查看浮层打开（展示当前选中镜头）。 */
  viewing: boolean;
  viewerMode?: "image" | "video";
  /** 查看器对比同类媒体的两个版本，独立于舞台的图像与视频对照。 */
  compareVersions?: boolean;
  candidateGroup?: string;
}

/** 只为当前镜头回退，不改写用户选中的对照模式。 */
export function shotPreviewMode(preview: ShotsView["preview"], shot?: ShotFacts): ShotsView["preview"] {
  if (shot?.reference) return "video";
  if (preview !== "compare" || (shot?.image && shot.video)) return preview;
  return shot?.video ? "video" : "image";
}

export function hasShotTaskOverlay(shot?: ShotFacts) {
  const status = shot?.task?.status;
  return status === "queued" || status === "running" || status === "failed";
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
  const missingImage = !shot.image || shot.status?.storyboard_status === "missing";
  const missingVideo = !shot.video || shot.status?.video_status === "missing";
  if (view.filter === "attention" && shot.task?.status !== "failed" && shot.status?.storyboard_status !== "stale"
    && !(shot.reference ? missingVideo : missingImage)) return false;
  if (view.filter === "no_image" && !missingImage) return false;
  if (view.filter === "no_video" && !missingVideo) return false;
  if (view.filter === "draft_video" && shot.status?.current_video_role !== "draft") return false;
  if (view.filter === "has_video" && missingVideo) return false;
  return matchesEpisodeItemSearch(view.query, { id: shot.id, text: shot.searchText });
}
