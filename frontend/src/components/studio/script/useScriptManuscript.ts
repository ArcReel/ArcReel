import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { useLocation } from "wouter";
import { useTranslation } from "react-i18next";
import { enqueueScriptWriting } from "@/actions/generation";
import { isResourceBusy, useActiveResourceIds, useLatestTasksByResource } from "@/stores/tasks-store";
import { errMsg } from "@/utils/async";
import { episodesApi } from "@/api/episodes";
import { ScriptEditCommandError } from "@/api/errors";
import type { EpisodeScriptSnapshot, ScriptEditOperation } from "@/api/types";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { useConfirmLeave, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { useAppStore } from "@/stores/app-store";
import { episodeDisplayName } from "@/utils/episode-display";
import { useAssistantStore } from "@/stores/assistant-store";
import { normalizeScriptFile, useProjectsStore } from "@/stores/projects-store";
import { useStudio, useStudioProject } from "../studio-context";
import { buildStudioPath } from "../studio-location";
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
  const { location, openFocus } = useStudio();
  const project = location.project;
  // 草稿连同开始编辑时看到的版本、锚点一起保留，后台刷新只更新列表。
  const [draft, setDraft] = useState<Draft>();
  const [review, setReview] = useState<EpisodeScriptSnapshot>();
  const [history, setHistory] = useState<boolean>();
  const confirmLeave = useConfirmLeave();
  const ad = projectData?.content_mode === "ad";
  const [view, setView] = useState<"body" | "episode" | "compare" | "book">("body");
  const source = view === "episode" || view === "compare";
  const editor = useRef<HTMLDivElement>(null);
  const [, navigate] = useLocation();
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [remove, setRemove] = useState<{ base: number; id: string }>();
  const slot = `episode-${episode}`;
  const running = useActiveResourceIds("text_script_writing", project).has(slot);
  const latestTask = useLatestTasksByResource(project, "text_script_writing").get(slot);
  const [redo, setRedo] = useState<number>();
  async function write(replace?: number) {
    if (isResourceBusy("text_script_writing", project, slot)) return;
    setRedo(undefined);
    setNotice("");
    const returnToScript = () => navigate(buildStudioPath({ ...location, session: null, approvalId: null }));
    const { pushToast } = useAppStore.getState();
    try {
      const { deduped } = await enqueueScriptWriting({ project, episode, redo: replace });
      if (!editor.current) {
        const name = episodeDisplayName(projectData?.episodes ?? [], episode, t);
        pushToast(deduped ? t("enqueue_deduped_toast") : t("writing_submitted", { name }), "info", {
          action: { label: t("writing_view_task"), onClick: returnToScript },
        });
      } else if (deduped) pushToast(t("enqueue_deduped_toast"), "info");
    } catch (error) {
      if (editor.current) setNotice(errMsg(error));
      else pushToast(t("submit_failed", { message: errMsg(error) }), "error", {
        action: { label: t("script_back"), onClick: returnToScript },
      });
    }
  }
  const at = (i: number) => (items[i] ? identity(items[i], kind) : null);
  const discard = () => {
    setDraft(undefined);
    setReview(undefined);
    setNotice("");
  };
  const refresh = () => refreshAfterWrite(project, t, { scope: { episodes: [episode], assets: true } });

  async function begin(after: string | null, selection = "") {
    setNotice("");
    setRemove(undefined);
    setRedo(undefined);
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
    setDraft({ base, file: path, kind, after, parts: [blank(kind, selection)] });
    setJump({ id: "new" });
  }

  async function commit(base: number, operation: ScriptEditOperation, ...following: ScriptEditOperation[]) {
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
  }

  async function save() {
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
  }
  function allowNavigation(to: string) {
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
  useLeaveGuard({ dirty: !!draft, saving: busy, save, discard, allowNavigation });

  const latest = review && draft ? rows(review.script, draft.kind) : [];
  const focus = draft?.original ? identity(draft.original, draft.kind) : draft?.after;
  const current = latest.find((item) => identity(item, kind) === focus);
  const anchor = current ? focus : latest.length ? identity(latest[latest.length - 1], kind) : null;
  function adopt() {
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
  }

  function changeView(next: typeof view) {
    if (view === next) return;
    function switchView() {
      setNotice("");
      setRemove(undefined);
      setRedo(undefined);
      setView(next);
    }
    if (next === "episode" || next === "compare") setSourceOpened(true);
    if (view !== "book" && next !== "book" && (!sourceDirty || next !== "body") && (!draft || next !== "episode")) switchView();
    else confirmLeave(switchView);
  }

  function askAgent(selection?: string) {
    const assistant = useAssistantStore.getState();
    if (!location.session) assistant.setIsDraftSession(true);
    const request = [t("script_request", { episode }), selection && t("source_handoff"), selection];
    assistant.setInput([assistant.input, ...request].filter(Boolean).join("\n"));
    openFocus({ kind: "session", session_id: location.session ?? "new" });
  }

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

  function focusShot(id: string) {
    const focus = () => {
      if (view === "episode") setView("compare");
      if (view === "book") setView("body");
      useStudioStore.getState().setInspectorDrawerOpen(false);
      setActive(id);
      setJump({ id });
    };
    if (view === "book") confirmLeave(focus);
    else focus();
  }

  return {
    active: active && cards.some(c => c.id === active) ? active : cards[0]?.id,
    setActive, jump, setJump, focusShot, locate, passage, cards, timings, patch,
    read, episode, file, revision, kind, items, writing, editor, busy, canEdit, ad, meta,
    history, setHistory, review, current, latest, anchor, adopt, notice, setNotice,
    draft, save, discard, commit, remove, setRemove, redo, setRedo,
    at, source, sourceOpened, setSourceOpened, sourceDirty, setSourceDirty, paragraphs, setSourceText,
    view, changeView, write, running, latestTask, askAgent, begin, allowNavigation,
  };
}

// Initial read is a single batch. Editing only sends changed speech, never camera prompts or generated media.
function useManuscriptTiming(project: string, cards: { id: string; row: Shot }[], kind: Kind,
  rate?: number | null, language?: string | null) {
  const [timings, setTimings] = useState<Record<string, number>>({});
  const estimates = useRef(new Map<string, { key: string; seconds: number }>());
  useEffect(() => {
    if (!cards.length) return;
    const controller = new AbortController();
    async function estimate() {
      const entries = cards.map(({ id, row }) => {
        const speech = { [shapes[kind].id]: id, novel_text: row.novel_text, utterances: row.utterances,
          voiceover_text: row.voiceover_text, text: row.text };
        const key = JSON.stringify([project, kind, rate, language, speech]);
        return { id, key, speech };
      });
      const missing = entries.filter(({ id, key }) => estimates.current.get(id)?.key !== key);
      if (!missing.length) return;
      try {
        const result = await episodesApi.estimateScriptTiming(project, { [kind]: missing.map(e => e.speech) }, controller.signal);
        if (controller.signal.aborted) return;
        const next = new Map<string, { key: string; seconds: number }>();
        for (const { id, key } of entries) {
          const cached = estimates.current.get(id);
          next.set(id, cached?.key === key ? cached : { key, seconds: result[id] ?? 0 });
        }
        estimates.current = next;
        setTimings(Object.fromEntries([...next].map(([id, e]) => [id, e.seconds])));
      } catch {
        if (!controller.signal.aborted) setTimings(prev => {
          const next = { ...prev };
          for (const { id } of missing) delete next[id];
          return next;
        });
      }
    }
    const timer = setTimeout(() => void estimate(), 200);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [project, cards, kind, rate, language]);
  return timings;
}

export const ScriptContext = createContext<ReturnType<typeof useScriptManuscript> | null>(null);

export function useScript() {
  const script = useContext(ScriptContext);
  if (!script) throw new Error("Missing script stage");
  return script;
}
