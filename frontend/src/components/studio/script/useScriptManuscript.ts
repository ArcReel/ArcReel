import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useAuthoringRequest } from "../agent/useAuthoringRequest";
import { episodesApi } from "@/api/episodes";
import { ScriptEditCommandError } from "@/api/errors";
import type { EpisodeScriptSnapshot, ScriptEditOperation } from "@/api/types";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { useConfirmLeave, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { normalizeScriptFile, useProjectsStore } from "@/stores/projects-store";
import { buildMentionLookup } from "@/utils/reference-mentions";
import { useStudio, useStudioProject } from "../studio-context";
import { isSessionChange } from "../studio-location";
import { blank, changedFields, identity, rows, shapes, splitDuration, splitShot, type Kind, type Shot } from "./content";

import type { EpisodeScriptRead } from "../shots/episode-shots";
import { useStudioStore } from "../studio-store";
import { linkParagraphs } from "./manuscript";

interface Draft {
  file: string;
  kind: Kind;
  base: number;
  original?: Shot;
  after: string | null;
  parts: Shot[];
  // 仅拆镜时记录。手改即使碰巧与某次平分相同，后续冲突也要保留。
  autoDuration?: boolean[];
}

export function useScriptManuscript(episode: number, read: EpisodeScriptRead) {
  const { status, file, revision, kind, shots } = read;
  const items = useMemo(() => shots.map(shot => shot.row), [shots]);
  const writing = useProjectsStore(s => file ? s.currentScripts[file]?.metadata?.writing : undefined);
  const projectData = useStudioProject();
  const lookup = useMemo(() => buildMentionLookup(projectData), [projectData]);
  const meta = projectData?.episodes.find(entry => entry.episode === episode);
  const [active, setActive] = useState<string>();
  const [sourceText, setSourceText] = useState("");
  const [sourceDirty, setSourceDirty] = useState(false);
  const [sourceOpened, setSourceOpened] = useState(false);
  const [passage, setPassage] = useState<{ index: number }>();
  const locate = useCallback((index: number) => {
    useStudioStore.getState().setInspectorDrawerOpen(false);
    setPassage({ index });
  }, []);
  const [jump, setJump] = useState<{ id: string }>();
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const project = location.project;
  // 草稿连同开始编辑时看到的版本、锚点一起保留，后台刷新只更新列表。
  const [draft, setDraft] = useState<Draft>();
  const [review, setReview] = useState<EpisodeScriptSnapshot>();
  const [history, setHistory] = useState<boolean>();
  const confirmLeave = useConfirmLeave();
  const [view, setView] = useState<"body" | "episode" | "compare">("body");
  const source = view === "episode" || view === "compare";
  const editor = useRef<HTMLDivElement>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [remove, setRemove] = useState<{ base: number; id: string }>();
  const author = useAuthoringRequest({ mode: "episode", episodeId: episode });
  const at = useCallback((i: number) => (items[i] ? identity(items[i], kind) : null), [items, kind]);
  const discard = useCallback(() => {
    setDraft(undefined);
    setReview(undefined);
    setNotice("");
  }, []);
  const refresh = useCallback(
    () => refreshAfterWrite(project, t, { scope: { episodes: [episode], assets: true } }),
    [project, t, episode],
  );

  const liveRef = useRef({
    status, file, revision, kind, sourceText, draft, history, busy, view, sourceDirty,
    location, project, episode, t, confirmLeave, author, refresh, discard,
  });
  useLayoutEffect(() => {
    liveRef.current = {
      status, file, revision, kind, sourceText, draft, history, busy, view, sourceDirty,
      location, project, episode, t, confirmLeave, author, refresh, discard,
    };
  });

  const begin = useCallback(async (after: string | null, selection = "", selectionEnd = 0) => {
    const { status, file, revision, kind, sourceText, project, episode, t, refresh } = liveRef.current;
    setNotice("");
    setRemove(undefined);
    let base = revision;
    let path = file;
    if (status === "missing") {
      setBusy(true);
      try {
        const start = await episodesApi.startBlankScript(project, episode);
        path = normalizeScriptFile(start.script_file);
        const snapshot = await episodesApi.getScript(project, start.script_file);
        if ((await refresh()) !== "success") return;
        if (!snapshot || rows(snapshot.script, kind).length) {
          setNotice(t("script_reload"));
          return;
        }
        base = snapshot.revision;
      } catch (error) {
        setNotice(String(error));
        return;
      } finally {
        setBusy(false);
      }
    }
    if (!base || !path) return;
    setView("body");
    setActive("new");
    const shot = blank(kind, selection);
    if (selection && selectionEnd >= selection.length && selectionEnd <= sourceText.length
      && sourceText.slice(selectionEnd - selection.length, selectionEnd) === selection) {
      const end = Array.from(sourceText.slice(0, selectionEnd)).length;
      shot.source_anchor = { start: end - Array.from(selection).length, end };
    }
    setDraft({ base, file: path, kind, after, parts: [shot] });
    setJump({ id: "new" });
  }, []);

  const commit = useCallback(async (base: number, operation: ScriptEditOperation, ...following: ScriptEditOperation[]) => {
    const { draft, file, busy, project, episode, history, t, refresh, discard } = liveRef.current;
    const path = draft?.file ?? file;
    if (!path || busy) return false;
    setBusy(true);
    setNotice("");
    setReview(undefined);
    try {
      const result = await episodesApi.editScriptBatch(project, {
        episode,
        expected_script_file: path,
        expected_revision: base,
        operations: [operation, ...following],
      });
      // 写入已生效，不能让用户重提同一批操作。刷新失败时留在当前页。
      discard();
      if (history) setHistory(false);
      if (operation.op === "insert_after" && result.affected_ids[0]) setActive(result.affected_ids[0]);
      setRemove(undefined);
      if ((await refresh()) !== "success") return false;
      if (result.warnings?.length) {
        const ids = [...new Set(result.warnings.map((w) => w.unit_id ?? w.name).filter(Boolean))];
        setNotice(t("script_warning", { ids: ids.join(", ") }));
      }
      return true;
    } catch (error) {
      if (
        error instanceof ScriptEditCommandError &&
        error.result.problems.some((p) => p.code === "revision_conflict")
      ) {
        const ids = [...new Set(error.result.changes?.flatMap((row) => row.changed_ids))];
        setNotice(t("script_conflict", { number: error.result.revision, ids: ids.join(", ") }));
        if (draft) setReview((await episodesApi.getScript(project, path).catch(() => null)) ?? undefined);
        else await refresh();
      } else setNotice(error instanceof Error ? error.message : String(error));
      return false;
    } finally {
      setBusy(false);
    }
  }, []);

  const save = useCallback(async () => {
    const { draft, discard } = liveRef.current;
    if (!draft) return true;
    const { base, original, after, parts } = draft;
    if (!original) {
      if (parts.length === 1) return commit(base, { op: "insert_after", after_id: after, item: parts[0] });
      // 临时标识只在这一批内用来指向第一镜。两个正式镜号均在服务端持锁分配。
      return commit(
        base,
        { op: "insert_after", after_id: after, item: { ...parts[0], [shapes[draft.kind].id]: "draft" } },
        { op: "insert_after", after_id: "draft", item: parts[1] },
      );
    }
    const id = identity(original, draft.kind);
    if (parts.length > 1) return commit(base, { op: "split", id, parts });
    const fields = changedFields(original, parts[0]);
    if (!Object.keys(fields).length) {
      discard();
      return true;
    }
    return commit(base, { op: "update", id, fields });
  }, [commit]);

  const allowNavigation = useCallback((to: string) => isSessionChange(liveRef.current.location, to), []);
  useLeaveGuard({ dirty: !!draft, saving: busy, save, discard, allowNavigation });

  const latest = useMemo(() => (review && draft ? rows(review.script, draft.kind) : []), [review, draft]);
  const focus = draft?.original ? identity(draft.original, draft.kind) : draft?.after;
  const current = useMemo(() => latest.find((item) => identity(item, kind) === focus), [latest, kind, focus]);
  const anchor = current ? focus : latest.length ? identity(latest[latest.length - 1], kind) : null;
  const adopt = useCallback(() => {
    if (!draft || !review) return;
    const { original, autoDuration } = draft;
    // 拆镜会复制原稿。各段只保留相对原稿实际改动的字段，其他字段以核对过的版本为准。
    const parts = original && current
      ? draft.parts.map((part, i) => {
          const merged = { ...current, ...changedFields(original, part) };
          if (autoDuration) {
            merged.duration_seconds = autoDuration[i] ? splitDuration(current.duration_seconds, i) : part.duration_seconds;
          }
          return merged;
        })
      : draft.parts;
    setDraft({ ...draft, base: review.revision, original: draft.original && current, after: anchor ?? null, parts });
    setJump({ id: draft.original && current ? identity(current, kind) : "new" });
    setReview(undefined);
    setNotice("");
  }, [draft, review, current, anchor, kind]);

  const changeView = useCallback((next: typeof view) => {
    const { view, sourceDirty, draft, confirmLeave } = liveRef.current;
    if (view === next) return;
    function switchView() {
      setNotice("");
      setRemove(undefined);
      setView(next);
    }
    if (next === "episode" || next === "compare") setSourceOpened(true);
    if ((!sourceDirty || next !== "body") && (!draft || next !== "episode")) switchView();
    else confirmLeave(switchView);
  }, []);

  const askAgent = useCallback((selection?: string) => {
    const { t, episode, author } = liveRef.current;
    const request = [t("script_request", { episode }), selection && t("source_handoff"), selection];
    author.prefill(request.filter(Boolean).join("\n"), t("script_session_title", { episode }));
  }, []);

  const canEdit = !!meta && (status === "missing" || (status === "ready" && !!revision));
  const patch = useCallback((shot: Shot, index: number, fields: Shot | "split") => {
    setDraft(prev => {
      const base: Draft | undefined = prev ?? (file && revision ? { file, kind, original: shot, after: null, base: revision, parts: [shot] } : undefined);
      if (!base) return;
      if (fields === "split") {
        const auto = shot.duration_seconds === base.original?.duration_seconds;
        return { ...base, parts: splitShot(shot, kind), autoDuration: [auto, auto] };
      }
      return {
        ...base,
        parts: base.parts.map((p, j) => j === index ? { ...p, ...fields } : p),
        autoDuration: base.autoDuration?.map((auto, j) => index === j && "duration_seconds" in fields ? false : auto),
      };
    });
  }, [file, revision, kind]);

  // A remote deletion or reordering must never make an unsaved card disappear.
  const cards = useMemo(() => {
    const list = items.map(row => ({ row, id: identity(row, kind), part: -1 }));
    if (!draft) return list;
    const original = draft.original && identity(draft.original, draft.kind);
    const index = original ? list.findIndex(c => c.id === original)
      : draft.after ? list.findIndex(c => c.id === draft.after) + 1 : 0;
    const offset = index < 0 || (!index && !original && draft.after) ? list.length : index;
    list.splice(offset, original && index >= 0 ? 1 : 0, ...draft.parts.map((row, part) => ({
      row, id: part ? "split" : original ?? "new", part,
    })));
    return list;
  }, [draft, items, kind]);
  const timings = useManuscriptTiming(project, cards, kind, projectData?.speech_rate_units_per_second, projectData?.source_language);
  const paragraphs = useMemo(() => linkParagraphs(sourceText, items, kind), [sourceText, items, kind]);

  const focusShot = useCallback((id: string) => {
    if (liveRef.current.view === "episode") setView("compare");
    useStudioStore.getState().setInspectorDrawerOpen(false);
    setActive(id);
    setJump({ id });
  }, []);

  const resolvedActive = active && cards.some(c => c.id === active) ? active : cards[0]?.id;

  return useMemo(() => ({
    active: resolvedActive,
    setActive, jump, setJump, focusShot, locate, passage, cards, timings, patch, lookup,
    read, episode, file, revision, kind, items, writing, editor, busy, canEdit, meta,
    history, setHistory, review, current, latest, anchor, adopt, notice, setNotice,
    draft, save, discard, commit, remove, setRemove,
    at, source, sourceOpened, setSourceOpened, sourceDirty, setSourceDirty, paragraphs, setSourceText,
    view, changeView, author, askAgent, begin, allowNavigation,
  }), [
    resolvedActive, jump, focusShot, locate, passage, cards, timings, patch, lookup,
    read, episode, file, revision, kind, items, writing, busy, canEdit, meta,
    history, review, current, latest, anchor, adopt, notice,
    draft, save, discard, commit, remove,
    at, source, sourceOpened, sourceDirty, paragraphs,
    view, changeView, author, askAgent, begin, allowNavigation,
  ]);
}

interface SpeechCacheEntry {
  id: string;
  kind: Kind;
  speech: Record<string, unknown>;
  rowKey: string;
}

const speechEntryCache = new WeakMap<Shot, SpeechCacheEntry>();

function getSpeechEntry(id: string, row: Shot, kind: Kind): SpeechCacheEntry {
  const hit = speechEntryCache.get(row);
  if (hit && hit.id === id && hit.kind === kind) return hit;
  const speech = {
    [shapes[kind].id]: id,
    novel_text: row.novel_text,
    voiceover_text: row.voiceover_text,
    voiceover: row.voiceover,
    video_prompt: row.video_prompt,
    text: row.text,
  };
  const entry: SpeechCacheEntry = { id, kind, speech, rowKey: JSON.stringify(speech) };
  speechEntryCache.set(row, entry);
  return entry;
}

const EMPTY_TIMINGS: Record<string, number> = {};

// 首次整批估时，之后只重估输入有变化的镜头。
function useManuscriptTiming(project: string, cards: { id: string; row: Shot }[], kind: Kind,
  rate?: number | null, language?: string | null) {
  const [estimates, setEstimates] = useState(() => new Map<string, { key: string; seconds: number }>());
  const scopePrefix = useMemo(() => JSON.stringify([project, kind, rate ?? null, language ?? null]), [project, kind, rate, language]);
  const entries = useMemo(() => cards.map(({ id, row }) => {
    const cached = getSpeechEntry(id, row, kind);
    return { id, key: scopePrefix + cached.rowKey, speech: cached.speech };
  }), [scopePrefix, cards, kind]);

  useEffect(() => {
    const missing = entries.filter(({ id, key }) => estimates.get(id)?.key !== key);
    if (!missing.length) return;
    const controller = new AbortController();
    async function estimate() {
      try {
        const result = await episodesApi.estimateScriptTiming(project, { [kind]: missing.map(e => e.speech) }, controller.signal);
        if (controller.signal.aborted) return;
        const next = new Map<string, { key: string; seconds: number }>();
        for (const { id, key } of entries) {
          const cached = estimates.get(id);
          next.set(id, cached?.key === key ? cached : { key, seconds: result[id] ?? 0 });
        }
        setEstimates(next);
      } catch {
        // 估时不可用时保留上次成功结果，改回原文仍可立即展示。
      }
    }
    const timer = setTimeout(() => void estimate(), 200);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [project, entries, kind, estimates]);

  return useMemo(() => {
    if (estimates.size === 0) return EMPTY_TIMINGS;
    const next: Record<string, number> = {};
    let hasAny = false;
    for (const { id, key } of entries) {
      const cached = estimates.get(id);
      if (cached?.key === key) {
        next[id] = cached.seconds;
        hasAny = true;
      }
    }
    return hasAny ? next : EMPTY_TIMINGS;
  }, [entries, estimates]);
}

export const ScriptContext = createContext<ReturnType<typeof useScriptManuscript> | null>(null);

export function useScript() {
  const script = useContext(ScriptContext);
  if (!script) throw new Error("Missing script stage");
  return script;
}
