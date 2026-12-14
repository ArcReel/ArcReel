import { useCallback, useContext, useEffect, useLayoutEffect, useRef, useState } from "react";

import { errMsg } from "@/utils/async";

import { EditUnitRetentionContext, useRetainWhile } from "./edit-unit-retention";

import { useLeaveGuard } from "./LeaveGuard";

export type SaveStatus = "idle" | "saving" | "saved" | "error";

const SAVED_DISPLAY_MS = 2000;

export type MergeEdits<T> = (input: {
  base: T;
  submitted: T;
  current: T;
  saved: T;
  value: T;
}) => { saved: T; value: T };

/** 规范化后没有要写入的内容，采用已观察到的最新值。 */
export const NO_CHANGES = Symbol("no changes");

/** 写入已确认，刷新失败由刷新入口提示。保留回执，但不放行后续动作。 */
export class SavedWithoutRefresh<T> {
  readonly saved: T;

  readonly external: T | undefined;

  constructor(saved: T, external?: T) {
    this.saved = saved;
    this.external = external;
  }
}

export interface EditUnitOptions<T> {
  source: T;
  /** 多步保存结算时可取走此前的外部快照。此后到达的更新仍会在结算后应用。 */
  save: (value: T, savedValue: T, captureSource?: () => T | undefined) =>
    Promise<T | void | typeof NO_CHANGES | SavedWithoutRefresh<T>>;
  isEqual?: (a: T, b: T) => boolean;
  /** 即使内容与上次读取相同，来源也可能比保存回执更新。仅用于接收快照，不参与草稿比较。 */
  isNewerSource?: (source: T, seen: T, saved: T) => boolean;
  /** 按原值校验的写入要保留实际编辑起点。放弃草稿时才采用最新内容。 */
  preserveDraftBase?: boolean;
  /** 保存期间又有输入时，将它合入成功或部分成功的结果，并保留冲突校验需要的原值。 */
  mergeEdits?: MergeEdits<T>;
  leaveTitle?: string;
  allowNavigation?: (to: string) => boolean;
}

export interface SaveAndGenerateOptions {
  confirm?: () => boolean | Promise<boolean>;
}

export interface EditUnit<T> {
  value: T;
  savedValue: T;
  setValue: (next: T | ((prev: T) => T)) => void;
  dirty: boolean;
  status: SaveStatus;
  error: string | null;
  externallyUpdated: boolean;
  externalChangeMessage?: string;
  save: () => Promise<boolean>;
  discard: () => void;
  saveAndGenerate: (generate: () => unknown, options?: SaveAndGenerateOptions) => Promise<boolean>;
}

interface UnitState<T> {
  value: T;
  saved: T;
  seenSource: T;
  status: SaveStatus;
  error: string | null;
  /** 放弃草稿时采用的最新内容，可能先由保存回执带回，早于 source 刷新。 */
  external: { value: T } | null;
}

export class PartialSaveError<T> extends Error {
  readonly saved: T;
  readonly value: T | undefined;

  /** 已知的完整快照。续写校验用的 saved 可能只推进了部分字段。 */
  readonly external: T | undefined;

  constructor(message: string, { saved, value, external, cause }: { saved: T; value?: T; external?: T; cause?: unknown }) {
    super(message, { cause });
    this.name = "PartialSaveError";
    this.saved = saved;
    this.value = value;
    this.external = external;
  }
}

function jsonEqual<T>(a: T, b: T): boolean {
  return a === b || JSON.stringify(a) === JSON.stringify(b);
}

export function useEditUnit<T>({
  source,
  save: submit,
  isEqual = jsonEqual,
  isNewerSource,
  preserveDraftBase = false,
  mergeEdits,
  leaveTitle,
  allowNavigation,
}: EditUnitOptions<T>): EditUnit<T> {
  const [state, setState] = useState<UnitState<T>>(() => ({
    value: source,
    saved: source,
    seenSource: source,
    status: "idle",
    error: null,
    external: null,
  }));

  const latestSource = useRef(source);
  useLayoutEffect(() => { latestSource.current = source; }, [source]);

  let current = state;
  // 保存期间回改到原值也是一次输入，不能被先到的已提交快照覆盖。
  if (state.status !== "saving" && (
    !isEqual(source, state.seenSource) || isNewerSource?.(source, state.seenSource, state.saved)
  )) {
    if (isEqual(source, state.saved)) {
      current = { ...state, seenSource: source, external: null };
    } else if (isEqual(state.value, state.saved) || (preserveDraftBase && isEqual(state.value, source))) {
      current = { ...state, seenSource: source, saved: source, value: source, external: null };
    } else {
      current = {
        ...state,
        seenSource: source,
        saved: preserveDraftBase ? state.saved : source,
        external: isEqual(state.value, source) ? null : { value: source },
      };
    }
    setState(current);
  } else if (state.status !== "saving" && preserveDraftBase && state.external && isEqual(state.value, state.saved)) {
    current = { ...state, saved: state.external.value, value: state.external.value, external: null };
    setState(current);
  }

  const { value, saved, status, error } = current;
  const dirty = !isEqual(value, saved);
  const retention = useContext(EditUnitRetentionContext);

  useEffect(() => {
    if (status !== "saved") return;
    const timer = setTimeout(() => {
      setState((prev) => (prev.status === "saved" ? { ...prev, status: "idle" } : prev));
    }, SAVED_DISPLAY_MS);
    return () => clearTimeout(timer);
  }, [status]);

  const setValue = useCallback((next: T | ((prev: T) => T)) => {
    setState((prev) => ({
      ...prev,
      value: typeof next === "function" ? (next as (prev: T) => T)(prev.value) : next,
      status: prev.status === "saving" ? prev.status : "idle",
      error: null,
    }));
  }, []);

  const discard = useCallback(() => {
    setState((prev) => {
      const saved = prev.external ? prev.external.value : prev.saved;
      return { ...prev, saved, value: saved, status: "idle", error: null, external: null };
    });
  }, []);

  const save = useCallback(async () => {
    if (!dirty) return true;
    const submitted = value;
    let seenSource = current.seenSource;
    const captureSource = () => {
      seenSource = latestSource.current;
      // 新快照可能恰好改回原文，交给提交方按快照版本判断先后。
      return seenSource === current.seenSource ? current.external?.value : seenSource;
    };
    const settle = (
      next: T, draft: T, status: "saved" | "idle" | "error", message: string | null = null, observed?: T,
    ) => {
      setState((prev) => {
        const result = { saved: next, value: draft };
        const merged = isEqual(prev.value, submitted)
          ? result
          : mergeEdits?.({ base: saved, submitted, current: prev.value, ...result }) ?? { saved: next, value: prev.value };
        // 冲突重试可能读到与上次相同的外部版本。基线未推进时，放弃草稿仍要能回到它。
        const latest = observed === undefined ? next : observed;
        const keepPrevious = observed === undefined && preserveDraftBase && message !== null && isEqual(prev.saved, next);
        const previous = keepPrevious ? prev.external : null;
        return {
          ...prev,
          ...merged,
          seenSource,
          status,
          error: message,
          external: isEqual(merged.saved, latest) ? previous : { value: latest },
        };
      });
    };
    setState((prev) => ({ ...prev, status: "saving", error: null }));
    try {
      const result = preserveDraftBase
        ? await submit(submitted, saved, captureSource)
        : await submit(submitted, saved);
      if (result instanceof SavedWithoutRefresh) {
        settle(result.saved, result.saved, "idle", null, result.external);
        return false;
      }
      const next = result === NO_CHANGES
        ? current.external?.value ?? saved
        : result === undefined ? submitted : (result as T);
      settle(next, next, "saved");
      return true;
    } catch (err) {
      if (err instanceof PartialSaveError) {
        const { saved: partial, value: unsaved, external } = err as PartialSaveError<T>;
        settle(partial, unsaved === undefined ? submitted : unsaved, "error", errMsg(err), external);
        return false;
      }
      setState((prev) => ({ ...prev, status: "error", error: errMsg(err) }));
      return false;
    }
  }, [dirty, value, saved, submit, isEqual, mergeEdits, preserveDraftBase, current.external, current.seenSource]);

  const saveAndGenerate = useCallback(
    async (generate: () => unknown, options?: SaveAndGenerateOptions) => {
      if (options?.confirm && !(await options.confirm())) return false;
      if (!(await save())) return false;
      await generate();
      return true;
    },
    [save],
  );

  const discarding = useLeaveGuard({ dirty, saving: status === "saving", save, discard, title: leaveTitle, allowNavigation: retention?.message ? undefined : allowNavigation });
  useRetainWhile((dirty || status === "saving") && !discarding);

  return {
    value,
    savedValue: saved,
    setValue,
    dirty,
    status,
    error,
    externallyUpdated: Boolean(current.external || retention?.message) && dirty,
    externalChangeMessage: retention?.message,
    save,
    discard,
    saveAndGenerate,
  };
}
