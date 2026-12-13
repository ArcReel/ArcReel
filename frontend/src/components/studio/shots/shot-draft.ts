import { create } from "zustand";
import { episodesApi } from "@/api/episodes";
import { ScriptEditCommandError } from "@/api/errors";
import type { ScriptEditOperation } from "@/api/types";
import { refreshAfterWrite } from "@/components/canvas/shared/refreshAfterWrite";
import i18n from "@/i18n";
import { useAppStore } from "@/stores/app-store";
import { errMsg } from "@/utils/async";
import { changedFields, identity, rows, splitShot, type Kind, type Shot } from "../script/content";

/**
 * 检查器的单镜草稿。按「项目 / 集 / 镜号」保存在壳层之外：跨 1180、开合 Agent 或抽屉让检查器重挂时草稿不丢。
 * 草稿记下首次修改时读到的修订与原稿，保存时只提交相对原稿改动的字段；同镜被别处改过时服务端拒绝，草稿保留待作者核对。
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
  saving?: boolean;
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
  return !!draft && Object.keys(changedFields(draft.original, { ...draft.original, ...draft.patch })).length > 0;
}

/** 首次修改时冻结基准修订与原稿，之后只累积改动。 */
export function editShotDraft(target: ShotTarget, original: Shot, revision: number, patch: Shot) {
  const key = shotDraftKey(target);
  const draft = useShotDrafts.getState().drafts[key] ?? { base: revision, original, patch: {} };
  useShotDrafts.getState().put(key, { ...draft, notice: undefined, patch: { ...draft.patch, ...patch } });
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
  useShotDrafts.getState().put(key, { base: revision, original: current, patch: draft.patch });
}

/** 别处的写入没有碰到本次要改的字段（排序、生成落盘、改其他镜）时，按最新修订重放同一组字段即可。 */
function untouched(current: Shot | null, original: Shot | undefined, fields: Record<string, unknown>) {
  if (!current || !original) return false;
  return Object.keys(fields).every((field) => JSON.stringify(current[field] ?? null) === JSON.stringify(original[field] ?? null));
}

async function commit(target: ShotTarget, base: number, operation: ScriptEditOperation, rebased = false): Promise<boolean> {
  const key = shotDraftKey(target);
  const store = useShotDrafts.getState();
  const draft = store.drafts[key];
  if (draft?.saving && !rebased) return false;
  if (draft) store.put(key, { ...draft, saving: true, notice: undefined });
  try {
    const result = await episodesApi.editScriptBatch(target.project, {
      episode: target.episode,
      expected_script_file: target.file,
      expected_revision: base,
      operations: [operation],
    });
    // 写入已生效：先清草稿，刷新失败也不能让作者重提同一批操作。
    discardShotDraft(target);
    await refreshAfterWrite(target.project, i18n.t, { scope: { episodes: [target.episode], assets: true } });
    if (result.warnings?.length) {
      const ids = [...new Set(result.warnings.map((w) => w.unit_id ?? w.name).filter(Boolean))];
      useAppStore.getState().pushToast(i18n.t("dashboard:script_warning", { ids: ids.join(", ") }), "info");
    }
    return true;
  } catch (error) {
    const latest = useShotDrafts.getState().drafts[key];
    if (error instanceof ScriptEditCommandError && error.result.problems.some((p) => p.code === "revision_conflict")) {
      const ids = [...new Set(error.result.changes?.flatMap((row) => row.changed_ids))];
      const notice = i18n.t("dashboard:script_conflict", { number: error.result.revision, ids: ids.join(", ") });
      const snapshot = await episodesApi.getScript(target.project, target.file).catch(() => null);
      const current = snapshot
        ? (rows(snapshot.script, target.kind).find((row) => identity(row, target.kind) === target.id) ?? null)
        : null;
      if (!rebased && snapshot && operation.op === "update" && untouched(current, latest?.original, operation.fields)) {
        return commit(target, snapshot.revision, operation, true);
      }
      if (latest) {
        useShotDrafts.getState().put(key, {
          ...latest,
          saving: false,
          notice,
          conflict: snapshot ? { revision: snapshot.revision, current } : undefined,
        });
      } else {
        useAppStore.getState().pushToast(notice, "warning");
        await refreshAfterWrite(target.project, i18n.t, { scope: { episodes: [target.episode] } });
      }
      return false;
    }
    if (latest) useShotDrafts.getState().put(key, { ...latest, saving: false, notice: errMsg(error) });
    else useAppStore.getState().pushToast(errMsg(error), "error");
    return false;
  }
}

/** 保存当前草稿；无改动直接丢弃。返回 false 时原因写在草稿上，输入保留。 */
export async function saveShotDraft(target: ShotTarget): Promise<boolean> {
  const draft = useShotDrafts.getState().drafts[shotDraftKey(target)];
  if (!draft) return true;
  const fields = changedFields(draft.original, { ...draft.original, ...draft.patch });
  if (!Object.keys(fields).length) {
    discardShotDraft(target);
    return true;
  }
  return commit(target, draft.base, { op: "update", id: target.id, fields });
}

/** 拆成两镜：带上未保存的修改一起提交，首段沿用原镜号，新镜号由服务端分配。 */
export function splitShotDraft(target: ShotTarget, value: Shot, revision: number) {
  const draft = useShotDrafts.getState().drafts[shotDraftKey(target)];
  return commit(target, draft?.base ?? revision, { op: "split", id: target.id, parts: splitShot(value, target.kind) });
}
