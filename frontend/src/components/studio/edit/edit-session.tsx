import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { ApiRequestError } from "@/api/errors";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { useConfirmLeave, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { useAppStore } from "@/stores/app-store";
import { normalizeScriptFile, useProjectsStore } from "@/stores/projects-store";
import type {
  EditTimelinePreviewMedia,
  EditTimelineReadout,
  EditTimelineSummary,
  TimelineOperation,
} from "@/types/edit-timeline";
import { errMsg } from "@/utils/async";
import { buildEntityRevisionKey } from "@/utils/projects/project-changes";
import { useStudio, useStudioProject } from "../studio-context";
import { completeTimeline, parseStudioLocation } from "../studio-location";
import { clipLabel } from "./timeline-format";

/**
 * 剪辑阶段唯一的编辑状态：本集时间线列表、地址选中的时间线、它的正式修订与按同一修订排好的预览安排，
 * 以及在途提交与提交失败后保留的草稿。素材库、舞台、检查器与导出入口都从这里取同一份状态。
 *
 * - 手势在组件内本地试排，结束时调用 commit() 一次性提交整批操作，基线是手势开始时读到的修订。
 * - 提交被拒（基线过期）或结果不明时，整批操作留作草稿并重读最新版；不自动重提，由作者选择在最新版上重做或放弃。
 * - 其他窗口、Agent 或换版引起的变化按本集的实体修订重读，不改变选中项，也不覆盖草稿。
 * - 检查器里尚未保存的输入（字幕、秒数和音量）登记在 {@link INSPECTOR_SCOPE} 的离开拦截里：换选中项先询问，
 *   路由离开（换剪法、换阶段）经全局拦截询问；未保存期间导出与补片拿不到修订。
 */
const INSPECTOR_SCOPE = "edit-inspector";

export type EditSelection =
  | { kind: "clip"; id: string }
  | { kind: "audio"; id: string }
  /** 一句字幕：片段 ID 加镜头内第几句，与时间和切点无关。 */
  | { kind: "subtitle"; clipId: string; index: number; source: string };

interface NumericInput {
  field: string;
  text: string;
  /** 输入期间即使别处删掉片段或改变转场，也用这份读回来显示和构造操作。 */
  readout: EditTimelineReadout;
  change: { summary: string; operation: TimelineOperation } | null;
}

interface SubtitleInput {
  key: string;
  base: number;
  clip: string;
  index: number;
  source: string;
  text: string;
}

export interface EditDraft {
  base: number;
  summary: string;
  operations: TimelineOperation[];
  /** conflict：基线已过期被拒；unknown：请求结果不明，需核对最新修订。 */
  reason: "conflict" | "unknown";
  /** 冲突时服务端报告的最新修订；读到不早于它的版本才能重做。 */
  latest?: number;
  message: string;
}

export interface EditView {
  readout: EditTimelineReadout;
  media: EditTimelinePreviewMedia;
}

interface History {
  key: string;
  revision: number;
  undo: number[];
  redo: number[];
}
type Direction = "undo" | "redo";
export interface EditSession {
  undo: (() => void) | null;
  redo: (() => void) | null;
  prompt: string | null;
  setPrompt: (id: string | null) => void;
  project: string;
  episode: number;
  timelines: EditTimelineSummary[] | null;
  timeline: EditTimelineSummary | null;
  status: "loading" | "empty" | "ready" | "error" | "missing";
  error: string | null;
  view: EditView | null;
  /** 列表、读回与预览安排已刷新到同一修订。 */
  settled: boolean;
  selection: EditSelection | null;
  select: (selection: EditSelection | null, onSelected?: () => void) => void;
  saving: boolean;
  draft: EditDraft | null;
  /** 最近一次被拒的非冲突提交（入参不合法等），仅作提示。 */
  notice: string | null;
  dismissNotice: () => void;
  readOnly: boolean;
  commit: (summary: string, operations: TimelineOperation[], baseline?: EditTimelineReadout) => Promise<boolean>;
  /** 已按最新改动通知读到列表与读回（冲突时不早于报告的最新修订），才能在其上重做草稿。 */
  canRedo: boolean;
  redoDraft: () => Promise<boolean>;
  discardDraft: () => void;
  reload: () => void;
  switchTimeline: (id: string) => void;
  createTimeline: (name: string) => Promise<string | null>;
  /** 轨道上有拖动中的本地试排；松手提交或取消后复位。 */
  setTrial: (active: boolean) => void;
  /** 检查器里有尚未保存的输入；期间不开始拖动，也不交出导出修订。 */
  numericInput: NumericInput | null;
  setNumericInput: (input: NumericInput | null) => void;
  saveNumeric: () => Promise<boolean>;
  subtitleInput: SubtitleInput | null;
  typeSubtitle: (clipId: string, index: number, source: string, text: string | null) => void;
  saveSubtitle: () => Promise<boolean>;
  /** 可交给导出与补片的正式修订：已读回、预览安排同修订、无试排、未保存输入、在途提交与草稿时才有值。 */
  exportRevision: number | null;
  /** 舞台播放器的当前时刻（秒）；素材库按它摆放 BGM，检查器按它分割。只在事件处理中读取。 */
  playhead: () => number;
  /** 舞台播放器回报当前时刻，卸载时回报 0。 */
  setPlayhead: (time: number) => void;
}

const EditSessionContext = createContext<EditSession | null>(null);

export function useEditSession(): EditSession {
  const value = useContext(EditSessionContext);
  if (!value) throw new Error("useEditSession 只能在剪辑阶段内使用");
  return value;
}

/**
 * 地址里的 ?tl= 在列表中就选它。不在时（刚新建、别处刚建或链接失效）先等一次带着它重读的列表，
 * 重读后仍不存在才回落到最近修改的一条。返回 undefined 表示列表未到或还在确认。
 */
export function resolveTimeline(
  timelines: readonly EditTimelineSummary[] | null,
  routedId: string | null,
  checkedFor: string | null,
): EditTimelineSummary | null | undefined {
  if (!timelines) return undefined;
  const routed = routedId ? timelines.find((item) => item.id === routedId) : undefined;
  if (routed) return routed;
  if (routedId && checkedFor !== routedId) return undefined;
  return byRecentUpdate(timelines);
}

function byRecentUpdate(timelines: readonly EditTimelineSummary[]): EditTimelineSummary | null {
  return [...timelines].sort((a, b) => b.updated_at.localeCompare(a.updated_at))[0] ?? null;
}

function timelineConflict(error: unknown): number | "reread_timeline" | null {
  if (!(error instanceof ApiRequestError) || error.status !== 409) return null;
  const diagnostic = error.diagnostic as { code?: string; action?: string; latest_revision?: unknown } | undefined;
  if (diagnostic?.code === "revision_conflict" && typeof diagnostic.latest_revision === "number") {
    return diagnostic.latest_revision;
  }
  if (diagnostic?.action === "reread_timeline" &&
    (diagnostic.code === "video_version_conflict" || diagnostic.code === "recommendation_conflict")) {
    return "reread_timeline";
  }
  return null;
}

async function fetchView(project: string, id: string): Promise<EditView> {
  const readout = await API.getEditTimeline(project, id);
  // 预览安排固定取刚读到的修订，避免列表、读回与安排各自取到不同版本。
  const media = await API.getEditTimelinePreviewMedia(project, id, { revision: readout.revision });
  return { readout, media };
}

/** 服务端明确拒绝、未写入的请求；其余失败（断网、超时、5xx）结果不明。 */
function rejected(error: unknown): boolean {
  return error instanceof ApiRequestError && typeof error.status === "number" && error.status >= 400 && error.status < 500;
}

// 重读失败时保留上次读到的值：剪法身份、草稿与离开保护不因一次读失败而丢失，错误另行提示。
type Loaded<T> = { key: string; refresh: string; value?: T; error?: string };
function keep<T>(previous: Loaded<T> | null, key: string): T | undefined {
  return previous?.key === key ? previous.value : undefined;
}

export function EditSessionProvider({ episode, children }: { episode: number; children: ReactNode }) {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const project = location.project;
  const projectData = useStudioProject();
  const scriptFile = normalizeScriptFile(projectData?.episodes.find((entry) => entry.episode === episode)?.script_file);
  // 正式稿、换版与其他来源的剪辑写入都会改动这两处；本窗口写入同样触发，重读是幂等的。
  const script = useProjectsStore((s) => (scriptFile ? s.currentScripts[scriptFile] : undefined));
  const episodeRevision = useAppStore((s) => s.entityRevisions[buildEntityRevisionKey("episode", String(episode))] ?? 0);
  const [manual, setManual] = useState(0);
  const refreshKey = `${episodeRevision}:${manual}`;

  const scopeKey = JSON.stringify([project, episode]);
  const [list, setList] = useState<(Loaded<EditTimelineSummary[]> & { checked: string | null }) | null>(null);
  const timelines = list?.key === scopeKey ? list.value ?? null : null;
  const listError = list?.key === scopeKey ? list.error ?? null : null;

  const routed = location.selection?.kind === "timeline" || location.selection?.kind === "clip" ? location.selection : null;
  const routedId = routed?.timeline_id ?? null;
  // 地址指向列表里没有的剪法时，按这个 id 再读一次列表；只在出现新的未知 id 时变化。
  const [recheck, setRecheck] = useState<string | null>(null);
  if (timelines && routedId && recheck !== routedId && list?.checked !== routedId && !timelines.some((item) => item.id === routedId)) {
    setRecheck(routedId);
  }

  useEffect(() => {
    const controller = new AbortController();
    API.listEditTimelines(project, episode, { signal: controller.signal }).then(
      (result) => setList({ key: scopeKey, refresh: refreshKey, checked: recheck, value: result.timelines }),
      (error: unknown) => {
        if (!controller.signal.aborted) {
          setList((previous) => ({ key: scopeKey, refresh: refreshKey, checked: recheck, value: keep(previous, scopeKey), error: errMsg(error) }));
        }
      },
    );
    return () => controller.abort();
  }, [episode, project, scopeKey, refreshKey, recheck]);

  const [drafts, setDrafts] = useState<Record<string, EditDraft | undefined>>({});
  const [saving, setSaving] = useState(false);
  const [pendingRead, setPendingRead] = useState<{ revision: number; resolve: (ok: boolean) => void } | null>(null);
  const [failedRefreshKey, setFailedRefreshKey] = useState<string | null>(null);
  // 检查器在窄窗抽屉关闭时会卸载。输入和开始修改时的修订由剪辑会话保留。
  const [input, setInput] = useState<SubtitleInput | NumericInput | null>(null);

  // 列表重读期间和确认删除后，本地改动仍归地址里的剪法。保留它的读回与离开保护，
  // 但不把旧读回当成仍可写入的列表项。放弃修改后才按正常规则回落。
  const routedKey = JSON.stringify([project, routedId]);
  const draft = drafts[routedKey] ?? null;
  const subtitleInput = input && "clip" in input && input.key === routedKey ? input : null;
  const numericInput = input && "field" in input && input.readout.timeline.id === routedId ? input : null;
  const resolved = resolveTimeline(timelines, routedId, list?.checked ?? null);
  const missing = !!routedId && resolved?.id !== routedId && !!(numericInput || subtitleInput || draft || saving);
  const timeline = missing ? null : resolved ?? null;
  const timelineId = missing ? routedId : timeline?.id ?? null;

  // 从空列表新建时，SSE 可能先于写后刷新返回。此时只更新列表，定位交给创建请求。
  const creatingFrom = useRef<typeof location | null>(null);
  useLayoutEffect(() => () => { creatingFrom.current = null; }, [location]);

  // 默认选中与失效的 ?tl= 都以替换历史的方式写回地址，导出与补片读取的就是地址里的这条。
  useEffect(() => {
    if (!timelineId || routed?.timeline_id === timelineId || creatingFrom.current === location) return;
    go(completeTimeline(location, timelineId), { replace: true });
  }, [go, location, routed?.timeline_id, timelineId]);

  const [view, setView] = useState<Loaded<EditView> | null>(null);
  const viewKey = JSON.stringify([project, timelineId]);
  // 后发起的读取作废先发起的，提交后的读回与外部改动触发的重读不会互相覆盖成旧版。
  const loadToken = useRef(0);
  useEffect(() => {
    const token = ++loadToken.current;
    if (!timelineId || missing) return;
    fetchView(project, timelineId).then(
      (next) => { if (token === loadToken.current) setView({ key: viewKey, refresh: refreshKey, value: next }); },
      (error: unknown) => {
        if (token === loadToken.current) setView((previous) => ({ key: viewKey, refresh: refreshKey, value: keep(previous, viewKey), error: errMsg(error) }));
      },
    );
  }, [project, timelineId, viewKey, refreshKey, script, missing]);

  const current = view?.key === viewKey ? view.value ?? null : null;
  const viewError = view?.key === viewKey ? view.error ?? null : null;

  const putDraft = useCallback((key: string, value: EditDraft | undefined) => setDrafts((all) => ({ ...all, [key]: value })), []);
  const savingRef = useRef(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [trial, setTrial] = useState(false);
  const loadError = listError ?? viewError;
  const error = failedRefreshKey === viewKey ? t("common:write_refresh_failed")
    : loadError ? t("edit_view_load_failed", { message: loadError }) : null;
  const readOnly = missing || !!error;
  const playheadTime = useRef(0);
  const playhead = useCallback(() => playheadTime.current, []);
  const setPlayhead = useCallback((time: number) => {
    playheadTime.current = time;
  }, []);

  // 保存、重做与导出共用同一轮列表和详情，不另发一个可能更早返回的读回请求。
  const listLoaded = list?.refresh === refreshKey;
  const viewLoaded = view?.key === viewKey && view.refresh === refreshKey;
  const settled = listLoaded && viewLoaded && !error && !!current && !!timeline &&
    timeline.revision === current.readout.revision && current.media.revision === current.readout.revision;
  useEffect(() => {
    if (!pendingRead || !listLoaded || (!missing && !listError && !viewLoaded)) return;
    pendingRead.resolve(settled && current.readout.revision >= pendingRead.revision);
  }, [current, listError, listLoaded, missing, pendingRead, settled, viewLoaded]);
  useEffect(() => () => pendingRead?.resolve(false), [pendingRead]);

  const refreshWorkspace = useCallback(async () => {
    return (await refreshAfterWrite(project, t, { scope: { episodes: [episode] } })) === "success";
  }, [episode, project, t]);
  const reload = useCallback(async () => {
    if (failedRefreshKey === viewKey) {
      if (!(await refreshWorkspace())) return;
      setFailedRefreshKey(null);
    }
    setManual((n) => n + 1);
  }, [failedRefreshKey, refreshWorkspace, viewKey]);

  const [history, setHistory] = useState<History>();
  const [prompt, setPrompt] = useState<string | null>(null);
  const confirmLeave = useConfirmLeave();
  const submit = useCallback(
    async (base: number, summary: string, operations: TimelineOperation[], restore?: { direction: Direction; revision: number }): Promise<boolean> => {
      if (!timelineId || savingRef.current) return false;
      savingRef.current = true;
      setSaving(true);
      setNotice(null);
      try {
        let written;
        try {
          written = restore ? await API.restoreEditTimeline(project, timelineId, base, restore.revision)
            : await API.editTimeline(project, timelineId, { base_revision: base, summary, operations });
        } catch (error) {
          // 整版恢复不能在他人的新修订上自动重放。普通操作仍走可重做的草稿路径。
          if (restore) {
            setNotice(errMsg(error));
            setManual((n) => n + 1);
            return false;
          }
          const conflict = timelineConflict(error);
          // 换版或裁尾建议变化时，旧输入绑定的视频版本已失效，不能作为草稿重放。
          if (conflict !== null || !rejected(error)) setInput(null);
          if (typeof conflict === "number") {
            const latest = conflict;
            putDraft(viewKey, { base, summary, operations, reason: "conflict", latest, message: t("edit_draft_conflict", { revision: latest }) });
          } else if (rejected(error)) {
            setNotice(errMsg(error));
          } else {
            putDraft(viewKey, { base, summary, operations, reason: "unknown", message: t("edit_draft_unknown", { message: errMsg(error) }) });
          }
          setManual((n) => n + 1);
          return false;
        }
        // 写入已确认，后续失败只能重试读取，不能把已落盘的操作重新变为草稿。
        setHistory((previous) => {
          const stack = previous?.key === viewKey && previous.revision === base ? previous : { undo: [], redo: [] };
          const undo = restore?.direction === "undo" ? stack.undo.slice(0, -1) : [...stack.undo, base];
          const redo = !restore ? [] : restore.direction === "undo" ? [...stack.redo, base] : stack.redo.slice(0, -1);
          return { key: viewKey, revision: written.revision, undo, redo };
        });
        putDraft(viewKey, undefined);
        setInput(null);
        const refreshed = await refreshWorkspace() && await new Promise<boolean>((resolve) => {
          setPendingRead({ revision: written.revision, resolve });
          setManual((n) => n + 1);
        });
        if (!refreshed) {
          // 点击其他阶段时，数值框失焦会先开始保存。用原地重试视图替换排队的离开动作。
          // 已写入的输入不再标脏，用户再次主动离开时也无须重复确认。
          confirmLeave(() => setFailedRefreshKey(viewKey), { scope: INSPECTOR_SCOPE });
        }
        return refreshed;
      } finally {
        savingRef.current = false;
        setPendingRead(null);
        setSaving(false);
      }
    },
    [confirmLeave, project, putDraft, refreshWorkspace, t, timelineId, viewKey],
  );

  const commit = useCallback(
    (summary: string, operations: TimelineOperation[], baseline = current?.readout) => {
      if (!baseline || baseline.timeline.id !== timelineId || draft || input || readOnly || !operations.length) return Promise.resolve(false);
      return submit(baseline.revision, summary, operations);
    },
    [current, draft, input, readOnly, submit, timelineId],
  );
  const canRedo =
    !!current && !!draft && settled && (draft.latest === undefined || current.readout.revision >= draft.latest);
  const redoDraft = useCallback(() => {
    if (!current || !draft || !canRedo) return Promise.resolve(false);
    return submit(current.readout.revision, draft.summary, draft.operations);
  }, [canRedo, current, draft, submit]);
  const discardDraft = useCallback(() => {
    setInput(null);
    putDraft(viewKey, undefined);
  }, [putDraft, viewKey]);

  const routedClip = routed?.kind === "clip" && routed.timeline_id === timelineId ? routed.clip_id : null;
  const allowNavigation = useCallback(
    (to: string, sameClip = false) => {
      const url = new URL(to, window.location.origin);
      const next = parseStudioLocation(url.pathname, url.search);
      const nextTimeline = next?.selection?.kind === "timeline" || next?.selection?.kind === "clip" ? next.selection.timeline_id : null;
      const nextClip = next?.selection?.kind === "clip" ? next.selection.clip_id : null;
      return !!next && next.project === project && next.episode === episode && next.stage === "edit" &&
        nextTimeline === timelineId && (!sameClip || nextClip === routedClip);
    },
    [episode, project, routedClip, timelineId],
  );
  useLeaveGuard({
    dirty: !!draft,
    saving,
    save: redoDraft,
    discard: discardDraft,
    title: t("edit_draft_leave_title"),
    saveLabel: t("edit_draft_redo"),
    allowNavigation,
  });

  // 字幕是当前路由片段内的选择。深链或历史导航离开这个片段后，返回也不应复活旧选择。
  const [subtitle, setSubtitle] = useState<{ key: string; selection: Extract<EditSelection, { kind: "subtitle" }> } | null>(null);
  if (subtitle && (subtitle.key !== viewKey || subtitle.selection.clipId !== routedClip)) setSubtitle(null);
  const selection = useMemo<EditSelection | null>(
    () => subtitle?.selection ?? (routedClip ? { kind: clipSelectionKind(routedClip), id: routedClip } : null),
    [routedClip, subtitle],
  );
  const typeSubtitle = useCallback((clipId: string, index: number, source: string, text: string | null) => {
    if (!current || numericInput || (subtitleInput && (subtitleInput.clip !== clipId || subtitleInput.index !== index))) return;
    setInput(text === null ? null : {
      key: viewKey, base: subtitleInput?.base ?? current.readout.revision, clip: clipId, index, source, text,
    });
  }, [current, numericInput, subtitleInput, viewKey]);
  const saveSubtitle = useCallback(() => {
    const text = subtitleInput?.text.trim();
    if (!subtitleInput || !text || draft || readOnly) return Promise.resolve(false);
    const { base, clip, index, source } = subtitleInput;
    const target = current?.readout.clips.find((item) => item.id === clip);
    const line = target?.subtitles?.find((item) => item.index === index);
    if (base === current?.readout.revision && text === line?.text) {
      setInput(null);
      return Promise.resolve(true);
    }
    return submit(base, t("edit_summary_subtitle", { clip: target ? clipLabel(target) : t("common:deleted"), n: index + 1 }), [
      { op: "set_subtitle", clip, index, source, text },
    ]);
  }, [current, draft, readOnly, submit, subtitleInput, t]);
  const saveNumeric = useCallback(() => {
    if (!numericInput || draft || readOnly) return Promise.resolve(false);
    const { readout, change } = numericInput;
    if (!change) {
      setInput(null);
      return Promise.resolve(true);
    }
    return submit(readout.revision, change.summary, [change.operation]);
  }, [draft, numericInput, readOnly, submit]);
  useLeaveGuard({
    scope: INSPECTOR_SCOPE,
    allowNavigation: (to) => allowNavigation(to, true),
    dirty: !!subtitleInput || !!numericInput,
    saving,
    save: numericInput ? saveNumeric : saveSubtitle,
    discard: () => setInput(null),
    title: t(numericInput ? "edit_draft_leave_title" : "edit_subtitle_leave_title"),
  });
  const select = useCallback(
    (next: EditSelection | null, onSelected?: () => void) => {
      if (!timelineId) return;
      if (JSON.stringify(next) === JSON.stringify(selection)) return onSelected?.();
      // 检查器有未保存输入时先询问保存或放弃，再换选中项
      confirmLeave(() => {
        setSubtitle(next?.kind === "subtitle" ? { key: viewKey, selection: next } : null);
        const clip = next && next.kind !== "subtitle" ? next.id : next?.kind === "subtitle" ? next.clipId : null;
        go(
          { ...location, selection: clip ? { kind: "clip", timeline_id: timelineId, clip_id: clip } : { kind: "timeline", timeline_id: timelineId } },
          { replace: true },
        );
        onSelected?.();
      }, { scope: INSPECTOR_SCOPE });
    },
    [confirmLeave, go, location, selection, timelineId, viewKey],
  );

  const switchTimeline = useCallback(
    (id: string) => go({ ...location, selection: { kind: "timeline", timeline_id: id } }),
    [go, location],
  );
  const createTimeline = useCallback(
    async (name: string) => {
      creatingFrom.current = location;
      let created;
      try {
        created = await API.createEditTimeline(project, episode, name);
      } catch (error) {
        if (creatingFrom.current === location) creatingFrom.current = null;
        return errMsg(error);
      }
      const refreshed = await refreshAfterWrite(project, t, { scope: { episodes: [episode] } });
      // 创建已落盘，即使工作台刷新失败也要重读列表并关闭弹窗，避免重复创建。
      setManual((n) => n + 1);
      if (creatingFrom.current !== location) return null;
      if (routedId) creatingFrom.current = null;
      if (refreshed === "success") {
        go({ ...location, selection: { kind: "timeline", timeline_id: created.timeline.id } });
      }
      return null;
    },
    [episode, go, location, project, routedId, t],
  );

  const status: EditSession["status"] =
    missing ? "missing"
      : error ? "error"
        : resolved === undefined ? "loading"
          : !timelines?.length ? "empty"
            : current ? "ready" : "loading";
  // 读到最新版、彼此修订一致，且没有在途提交与草稿，才把修订交给导出与补片。
  const exportRevision =
    status === "ready" && settled && !trial && !input && !saving && !draft
      ? current.readout.revision
      : null;

  const value = useMemo<EditSession>(() => {
    // 仅撤销本会话连续写入的修订，外部写入一到即停用旧栈。
    const restore = (direction: Direction) => {
      const revision = history?.[direction].at(-1);
      if (!revision || exportRevision === null || history?.key !== viewKey || history.revision !== exportRevision) return null;
      return () => void submit(exportRevision, "", [], { direction, revision });
    };
    return {
      undo: restore("undo"),
      redo: restore("redo"),
      prompt, setPrompt,
      project,
      episode,
      timelines,
      timeline,
      status,
      error,
      view: current,
      settled,
      selection,
      select,
      saving,
      draft,
      notice,
      dismissNotice: () => setNotice(null),
      readOnly,
      commit,
      canRedo,
      redoDraft,
      discardDraft,
      reload: () => void reload(),
      switchTimeline,
      createTimeline,
      exportRevision,
      playhead,
      setPlayhead,
      setTrial,
      numericInput,
      setNumericInput: setInput,
      saveNumeric,
      subtitleInput,
      typeSubtitle,
      saveSubtitle,
    };
  },
    [history, viewKey, prompt, submit, canRedo, commit, createTimeline, current, discardDraft, draft, episode, error, exportRevision, notice, numericInput, playhead, project, readOnly, redoDraft, saveNumeric, saving, select, selection, setPlayhead, settled, status, switchTimeline, timeline, timelines, subtitleInput, typeSubtitle, saveSubtitle, reload],
  );
  return <EditSessionContext.Provider value={value}>{children}</EditSessionContext.Provider>;
}

export function clipSelectionKind(id: string) {
  return /^[ab][1-9]\d*$/.test(id) ? "audio" : "clip";
}
