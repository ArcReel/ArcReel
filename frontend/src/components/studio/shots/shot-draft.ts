import { create } from "zustand";
import { episodesApi } from "@/api/episodes";
import { ScriptEditCommandError } from "@/api/errors";
import type { ScriptEditOperation } from "@/api/types";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import i18n from "@/i18n";
import { useAppStore } from "@/stores/app-store";
import { errMsg } from "@/utils/async";
import { changedFields, identity, rows, splitShot, type Kind, type Shot } from "../script/content";

export interface ShotTarget {
  project: string;
  episode: number;
  file: string;
  kind: Kind;
  id: string;
}

type DraftOperation = Extract<ScriptEditOperation, { op: "update" | "split" }>;

type ShotDraftSync =
  | { status: "editing"; notice?: string }
  | { status: "saving"; operation: DraftOperation["op"] }
  | { status: "awaiting_readback"; operation: DraftOperation["op"]; notice?: string }
  | { status: "conflict"; revision: number; current: Shot | null; notice: string };

export interface ShotDraft {
  base: number;
  original: Shot;
  patch: Shot;
  sync: ShotDraftSync;
}

interface DraftState {
  drafts: Record<string, ShotDraft>;
  put: (key: string, draft: ShotDraft | undefined) => void;
}

export const useShotDrafts = create<DraftState>((set) => ({
  drafts: {},
  put: (key, draft) =>
    set((state) => {
      const drafts = { ...state.drafts };
      if (draft) drafts[key] = draft;
      else delete drafts[key];
      return { drafts };
    }),
}));

export function shotDraftKey(target: Pick<ShotTarget, "project" | "episode" | "id">) {
  return JSON.stringify([target.project, target.episode, target.id]);
}

export function isDirty(draft: ShotDraft | undefined) {
  return !!draft && Object.keys(draft.patch).length > 0;
}

export function isShotDraftPending(draft: ShotDraft | undefined, operation?: DraftOperation["op"]) {
  const sync = draft?.sync;
  return (sync?.status === "saving" || sync?.status === "awaiting_readback")
    && (!operation || sync.operation === operation);
}

export function editShotDraft(target: ShotTarget, original: Shot, revision: number, patch: Shot) {
  const key = shotDraftKey(target);
  const draft = useShotDrafts.getState().drafts[key] ?? { base: revision, original, patch: {}, sync: { status: "editing" } };
  const pending = isShotDraftPending(draft);
  if (pending && (target.kind !== "video_units" || isShotDraftPending(draft, "split") || patch.text === undefined)) return;
  const next = changedFields(draft.original, { ...draft.patch, ...patch });
  useShotDrafts.getState().put(key, pending || Object.keys(next).length
    ? { ...draft, sync: draft.sync.status === "editing" ? { status: "editing" } : draft.sync, patch: next }
    : undefined);
}

export function discardShotDraft(target: Pick<ShotTarget, "project" | "episode" | "id">) {
  useShotDrafts.getState().put(shotDraftKey(target), undefined);
}

export function adoptLatest(target: ShotTarget) {
  const key = shotDraftKey(target);
  const draft = useShotDrafts.getState().drafts[key];
  if (draft?.sync.status !== "conflict" || !draft.sync.current) return;
  const { revision, current } = draft.sync;
  const patch = changedFields(current, draft.patch);
  useShotDrafts.getState().put(key, Object.keys(patch).length ? { base: revision, original: current, patch, sync: { status: "editing" } } : undefined);
}

async function commit(target: ShotTarget, draft: ShotDraft, operation: DraftOperation): Promise<boolean> {
  const key = shotDraftKey(target);
  const store = useShotDrafts.getState();
  if (isShotDraftPending(store.drafts[key])) return false;
  store.put(key, { ...draft, sync: { status: "saving", operation: operation.op } });
  try {
    const result = await episodesApi.editScriptBatch(target.project, {
      episode: target.episode,
      expected_script_file: target.file,
      expected_revision: draft.base,
      operations: [operation],
    });
    const latest = useShotDrafts.getState().drafts[key];
    const saved = { ...draft.original, ...draft.patch };
    const patch = target.kind === "video_units"
      ? changedFields(saved, { text: latest?.patch.text ?? draft.original.text })
      : {};
    store.put(key, {
      original: saved, base: result.revision, patch,
      sync: { status: "awaiting_readback", operation: operation.op },
    });
    if (result.warnings?.length) {
      const ids = [...new Set(result.warnings.map((w) => w.unit_id ?? w.name).filter(Boolean))];
      useAppStore.getState().pushToast(i18n.t("dashboard:script_warning", { ids: ids.join(", ") }), "info");
    }
    return reloadShotDraft(target);
  } catch (error) {
    if (error instanceof ScriptEditCommandError && error.result.problems.some((p) => p.code === "revision_conflict")) {
      const ids = [...new Set(error.result.changes?.flatMap((row) => row.changed_ids))];
      const notice = i18n.t("dashboard:script_conflict", { number: error.result.revision, ids: ids.join(", ") });
      const snapshot = await episodesApi.getScript(target.project, target.file).catch(() => null);
      const current = snapshot
        ? (rows(snapshot.script, target.kind).find((row) => identity(row, target.kind) === target.id) ?? null)
        : null;
      const latest = useShotDrafts.getState().drafts[key];
      if (latest && isDirty(latest)) {
        useShotDrafts.getState().put(key, {
          ...latest,
          sync: snapshot ? { status: "conflict", revision: snapshot.revision, current, notice } : { status: "editing", notice },
        });
      } else {
        discardShotDraft(target);
        useAppStore.getState().pushToast(notice, "warning");
      }
      await refreshAfterWrite(target.project, i18n.t, { scope: { episodes: [target.episode] } });
      return false;
    }
    const latest = useShotDrafts.getState().drafts[key];
    if (latest && isDirty(latest)) useShotDrafts.getState().put(key, { ...latest, sync: { status: "editing", notice: errMsg(error) } });
    else {
      discardShotDraft(target);
      useAppStore.getState().pushToast(errMsg(error), "error");
    }
    return false;
  }
}

export async function reloadShotDraft(target: ShotTarget): Promise<boolean> {
  const key = shotDraftKey(target);
  const pending = useShotDrafts.getState().drafts[key];
  if (pending?.sync.status !== "awaiting_readback") return false;
  const result = await refreshAfterWrite(target.project, i18n.t, { scope: { episodes: [target.episode], assets: true } });
  if (result === "success") {
    settleWrittenDraft(target, pending.base);
    return !useShotDrafts.getState().drafts[key];
  }
  const draft = useShotDrafts.getState().drafts[key];
  if (draft?.sync === pending.sync) {
    useShotDrafts.getState().put(key, { ...draft, sync: { ...pending.sync, notice: i18n.t("common:write_refresh_failed") } });
  }
  return false;
}

export function settleWrittenDraft(target: ShotTarget, revision: number | null) {
  const draft = useShotDrafts.getState().drafts[shotDraftKey(target)];
  if (draft?.sync.status === "awaiting_readback" && revision !== null && revision >= draft.base) {
    useShotDrafts.getState().put(shotDraftKey(target), isDirty(draft) ? { ...draft, sync: { status: "editing" } } : undefined);
  }
}

export async function saveShotDraft(target: ShotTarget): Promise<boolean> {
  const draft = useShotDrafts.getState().drafts[shotDraftKey(target)];
  if (!draft) return true;
  if (draft.sync.status === "awaiting_readback") return reloadShotDraft(target);
  return commit(target, draft, { op: "update", id: target.id, fields: draft.patch });
}

export function splitShotDraft(target: ShotTarget, value: Shot, revision: number) {
  const draft = useShotDrafts.getState().drafts[shotDraftKey(target)] ?? { base: revision, original: value, patch: {}, sync: { status: "editing" } };
  return commit(target, draft, { op: "split", id: target.id, parts: splitShot(value, target.kind) });
}

export async function editShotOrder(
  project: string, episode: number, file: string, revision: number, operation: ScriptEditOperation,
) {
  try {
    const result = await episodesApi.editScriptBatch(project, {
      episode, expected_script_file: file, expected_revision: revision, operations: [operation],
    });
    const refreshed = await refreshAfterWrite(project, i18n.t, { scope: { episodes: [episode] } });
    return { result, refreshed };
  } catch (error) {
    if (error instanceof ScriptEditCommandError && error.result.problems.some((p) => p.code === "revision_conflict")) {
      const ids = [...new Set(error.result.changes?.flatMap((row) => row.changed_ids))].join(", ");
      useAppStore.getState().pushToast(i18n.t("dashboard:script_conflict", { number: error.result.revision, ids }), "warning");
      await refreshAfterWrite(project, i18n.t, { scope: { episodes: [episode] } });
    } else useAppStore.getState().pushToast(errMsg(error), "error");
    return null;
  }
}
