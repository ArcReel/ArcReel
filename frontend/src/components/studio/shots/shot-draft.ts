import { create } from "zustand";
import { episodesApi } from "@/api/episodes";
import { ScriptEditCommandError } from "@/api/errors";
import type { ScriptEditOperation } from "@/api/types";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import i18n from "@/i18n";
import { useAppStore } from "@/stores/app-store";
import { errMsg } from "@/utils/async";
import { changedFields, identity, rows, splitShot, type Kind, type Shot } from "../script/content";

/**
 * 检查器的单镜草稿。按「项目 / 集 / 镜号」保存在壳层之外：跨 1180、开合 Agent 或抽屉让检查器重挂时草稿不丢。
 * 草稿记下首次修改时读到的修订与原稿，只留相对原稿真正改动的字段；改回原样即撤掉草稿，不再挡住后续刷新。
 * 保存与拆镜共用 `saving`：在途期间禁止重复提交，参考文稿可继续输入。写入成功但刷新失败时保留 `written`，按草稿显示已写内容并提供重读。
 */
export interface ShotTarget {
  project: string;
  episode: number;
  file: string;
  kind: Kind;
  id: string;
}

export interface ShotDraft {
  base: number;
  original: Shot;
  patch: Shot;
  saving?: "update" | "split";
  /** 已写入、等待读回的修订。刷新失败时保留，读到后只留下在途新增的修改。 */
  written?: number;
  notice?: string;
  /** 保存被拒后读到的最新修订与该镜现状；镜头已删除时为 null。 */
  conflict?: { revision: number; current: Shot | null };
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

/** 写入和读回都完成后，才能继续提交或放行挂起的导航。 */
export function isShotDraftPending(draft: ShotDraft | undefined) {
  return !!draft?.saving || draft?.written !== undefined;
}

/** 首次修改时冻结基准修订与原稿；之后只保留与原稿不同的字段，全部改回时撤掉草稿。 */
export function editShotDraft(target: ShotTarget, original: Shot, revision: number, patch: Shot) {
  const key = shotDraftKey(target);
  const draft = useShotDrafts.getState().drafts[key] ?? { base: revision, original, patch: {} };
  const pending = isShotDraftPending(draft);
  if (pending && (target.kind !== "video_units" || draft.saving === "split" || patch.text === undefined)) return;
  const next = changedFields(draft.original, { ...draft.patch, ...patch });
  useShotDrafts.getState().put(key, pending || Object.keys(next).length
    ? { ...draft, notice: draft.conflict || pending ? draft.notice : undefined, patch: next }
    : undefined);
}

export function discardShotDraft(target: Pick<ShotTarget, "project" | "episode" | "id">) {
  useShotDrafts.getState().put(shotDraftKey(target), undefined);
}

/** 采用最新版：以读到的现状为新原稿，保留作者自己改过的字段。 */
export function adoptLatest(target: ShotTarget) {
  const key = shotDraftKey(target);
  const draft = useShotDrafts.getState().drafts[key];
  if (!draft?.conflict?.current) return;
  const { revision, current } = draft.conflict;
  // 以现状为新原稿，只留下自己与现状仍不同的输入；别人改过、自己没动的字段沿用现状。
  const patch = changedFields(current, draft.patch);
  useShotDrafts.getState().put(key, Object.keys(patch).length ? { base: revision, original: current, patch } : undefined);
}

/**
 * 没有草稿时（如直接拆镜）也登记在途状态，检查器与离开拦截按同一份状态禁用。
 * 服务端判定修订冲突时不自动换修订重提（ADR 0004）：保留草稿与现状，由作者确认「采用最新版」后再提交实际差集。
 */
async function commit(target: ShotTarget, draft: ShotDraft, operation: ScriptEditOperation): Promise<boolean> {
  const key = shotDraftKey(target);
  const store = useShotDrafts.getState();
  if (isShotDraftPending(store.drafts[key])) return false;
  store.put(key, { ...draft, saving: operation.op === "split" ? "split" : "update", notice: undefined, conflict: undefined });
  try {
    const result = await episodesApi.editScriptBatch(target.project, {
      episode: target.episode,
      expected_script_file: target.file,
      expected_revision: draft.base,
      operations: [operation],
    });
    // 回执只确认送出的版本。即使作者在等待时改回原文（差集为空），也要保留相对已写稿的新差异。
    const latest = useShotDrafts.getState().drafts[key];
    const saved = { ...draft.original, ...draft.patch };
    const patch = target.kind === "video_units"
      ? changedFields(saved, { text: latest?.patch.text ?? draft.original.text })
      : {};
    store.put(key, {
      original: saved, base: result.revision, written: result.revision, patch,
      // 拆镜后必须先读回服务端分配的两段，不能让作者继续在拆分前的全文上改写第一段。
      saving: operation.op === "split" ? "split" : undefined,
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
          saving: undefined,
          notice,
          conflict: snapshot ? { revision: snapshot.revision, current } : undefined,
        });
        // 草稿冻结了原稿与修订，刷新只更新底下的读模型：之后放弃或采用后无差异时，检查器显示的就是最新稿。
        await refreshAfterWrite(target.project, i18n.t, { scope: { episodes: [target.episode] } });
      } else {
        discardShotDraft(target);
        useAppStore.getState().pushToast(notice, "warning");
        await refreshAfterWrite(target.project, i18n.t, { scope: { episodes: [target.episode] } });
      }
      return false;
    }
    const latest = useShotDrafts.getState().drafts[key];
    if (latest && isDirty(latest)) useShotDrafts.getState().put(key, { ...latest, saving: undefined, notice: errMsg(error) });
    else {
      discardShotDraft(target);
      useAppStore.getState().pushToast(errMsg(error), "error");
    }
    return false;
  }
}

/** 写后刷新：成功才撤掉草稿并返回 true；失败时草稿留在 `written` 状态，提示可重读，离开拦截不放行。 */
export async function reloadShotDraft(target: ShotTarget): Promise<boolean> {
  const key = shotDraftKey(target);
  const written = useShotDrafts.getState().drafts[key]?.written;
  const result = await refreshAfterWrite(target.project, i18n.t, { scope: { episodes: [target.episode], assets: true } });
  const draft = useShotDrafts.getState().drafts[key];
  if (result === "success") {
    settleWrittenDraft(target, written ?? null);
    return !useShotDrafts.getState().drafts[key];
  }
  if (written !== undefined && draft?.written === written) useShotDrafts.getState().put(key, { ...draft, notice: i18n.t("common:write_refresh_failed") });
  return false;
}

/** 读到写入后的修订（别处刷新成功）时撤掉 `written` 草稿。 */
export function settleWrittenDraft(target: ShotTarget, revision: number | null) {
  const draft = useShotDrafts.getState().drafts[shotDraftKey(target)];
  if (draft?.written !== undefined && revision !== null && revision >= draft.written) {
    useShotDrafts.getState().put(shotDraftKey(target), isDirty(draft) ? { ...draft, written: undefined, notice: undefined } : undefined);
  }
}

/** 保存当前草稿；无改动直接丢弃。返回 false 时原因写在草稿上，输入保留。 */
export async function saveShotDraft(target: ShotTarget): Promise<boolean> {
  const draft = useShotDrafts.getState().drafts[shotDraftKey(target)];
  if (!draft) return true;
  if (draft.written !== undefined) return reloadShotDraft(target);
  if (draft.saving) return false;
  return commit(target, draft, { op: "update", id: target.id, fields: draft.patch });
}

/** 拆成两镜：带上未保存的修改一起提交，首段沿用原镜号，新镜号由服务端分配。 */
export function splitShotDraft(target: ShotTarget, value: Shot, revision: number) {
  const draft = useShotDrafts.getState().drafts[shotDraftKey(target)] ?? { base: revision, original: value, patch: {} };
  return commit(target, draft, { op: "split", id: target.id, parts: splitShot(value, target.kind) });
}

/** Structural edits use the revision on screen and the IDs issued by the server. */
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
