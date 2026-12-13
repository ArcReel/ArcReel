import { create } from "zustand";
import { API } from "@/api";
import type { ReferenceUnitWrite } from "@/api/generation";
import type { RefreshProjectResult } from "./projects-store";
import { errMsg } from "@/utils/async";
import type { ReferenceUnitCapabilityMap, ReferenceVideoUnit } from "@/types";

interface AddUnitPayload {
  base_revision: number;
  prompt: string;
  duration_seconds?: number;
  note?: string | null;
  after_unit_id?: string;
}

interface PatchUnitPayload {
  base_revision: number;
  prompt?: string;
  duration_seconds?: number;
  note?: string | null;
}

export function referenceVideoCacheKey(projectName: string, episode: number): string {
  return `${projectName}::${episode}`;
}

interface ReferenceVideoStore {
  revisions: Record<string, number | undefined>;
  unitsByEpisode: Record<string, ReferenceVideoUnit[]>;
  unitCapabilitiesByEpisode: Record<string, ReferenceUnitCapabilityMap>;
  selectedUnitId: string | null;
  loading: boolean;
  error: string | null;

  loadUnits: (projectName: string, episode: number) => Promise<RefreshProjectResult>;
  addUnit: (projectName: string, episode: number, payload: AddUnitPayload) => Promise<ReferenceVideoUnit>;
  patchUnit: (
    projectName: string,
    episode: number,
    unitId: string,
    patch: PatchUnitPayload,
  ) => Promise<Pick<ReferenceUnitWrite, "unit" | "edit_result">>;
  deleteUnit: (projectName: string, episode: number, unitId: string, revision: number) => Promise<RefreshProjectResult>;
  moveUnit: (projectName: string, episode: number, unitId: string, afterUnitId: string | null, revision: number) => Promise<void>;
  select: (unitId: string | null) => void;
}

const _loadSeqByKey = new Map<string, number>();
let _loadSeq = 0;

function invalidateInFlightLoads(cacheKey: string, set: (patch: { loading: false }) => void): void {
  _loadSeqByKey.set(cacheKey, ++_loadSeq);
  set({ loading: false });
}

export const useReferenceVideoStore = create<ReferenceVideoStore>((set, get) => ({
  revisions: {},
  unitsByEpisode: {},
  unitCapabilitiesByEpisode: {},
  selectedUnitId: null,
  loading: false,
  error: null,

  loadUnits: async (projectName, episode) => {
    const cacheKey = referenceVideoCacheKey(projectName, episode);
    const seq = ++_loadSeq;
    _loadSeqByKey.set(cacheKey, seq);
    set({ loading: true, error: null });
    try {
      const { units, unit_capabilities, revision } = await API.listReferenceVideoUnits(projectName, episode);
      if (_loadSeqByKey.get(cacheKey) !== seq) return "cancelled";
      set((s) => ({
        unitsByEpisode: { ...s.unitsByEpisode, [cacheKey]: units },
        revisions: { ...s.revisions, [cacheKey]: revision },
        unitCapabilitiesByEpisode: { ...s.unitCapabilitiesByEpisode, [cacheKey]: unit_capabilities },
        loading: false,
      }));
      return "success";
    } catch (e) {
      if (_loadSeqByKey.get(cacheKey) !== seq) return "cancelled";
      set({ loading: false, error: errMsg(e) });
      return "failed";
    }
  },

  addUnit: async (projectName, episode, payload) => {
    const { unit, unit_capability, unit_capabilities, units, edit_result } = await API.addReferenceVideoUnit(
      projectName, episode, payload,
    );
    const key = referenceVideoCacheKey(projectName, episode);
    if (edit_result && (get().revisions[key] ?? 0) > edit_result.revision) return unit;
    invalidateInFlightLoads(key, set);
    set((s) => {
      const list = s.unitsByEpisode[key] ?? [];
      const anchor =
        payload.after_unit_id === undefined ? -1 : list.findIndex((u) => u.unit_id === payload.after_unit_id);
      const next = anchor === -1 ? [unit, ...list] : [...list.slice(0, anchor + 1), unit, ...list.slice(anchor + 1)];
      return {
        revisions: { ...s.revisions, [key]: units ? edit_result?.revision : undefined },
        unitsByEpisode: { ...s.unitsByEpisode, [key]: units ?? next },
        unitCapabilitiesByEpisode: {
          ...s.unitCapabilitiesByEpisode,
          [key]: unit_capabilities ?? { ...s.unitCapabilitiesByEpisode[key], [unit.unit_id]: unit_capability },
        },
        selectedUnitId: unit.unit_id,
      };
    });
    return unit;
  },

  patchUnit: async (projectName, episode, unitId, patch) => {
    const { unit, unit_capability, unit_capabilities, units, edit_result } = await API.patchReferenceVideoUnit(
      projectName,
      episode,
      unitId,
      patch,
    );
    const key = referenceVideoCacheKey(projectName, episode);
    // 迟到的写回执仍是后续输入的基准，但不能把已读到的较新列表退回旧稿。
    const receipt = { unit, edit_result };
    if (edit_result && (get().revisions[key] ?? 0) > edit_result.revision) return receipt;
    invalidateInFlightLoads(key, set);
    set((s) => {
      const list = s.unitsByEpisode[key] ?? [];
      return {
        revisions: { ...s.revisions, [key]: units ? edit_result?.revision : undefined },
        unitsByEpisode: {
          ...s.unitsByEpisode,
          [key]: units ?? list.map((u) => (u.unit_id === unitId ? unit : u)),
        },
        unitCapabilitiesByEpisode: {
          ...s.unitCapabilitiesByEpisode,
          [key]: unit_capabilities ?? { ...s.unitCapabilitiesByEpisode[key], [unitId]: unit_capability },
        },
      };
    });
    return receipt;
  },

  deleteUnit: async (projectName, episode, unitId, revision) => {
    await API.deleteReferenceVideoUnit(projectName, episode, unitId, revision);
    // DELETE 只返回 204。先移除已删除项，其余项保留实读修订，等列表刷新后再一起换版。
    const key = referenceVideoCacheKey(projectName, episode);
    set((s) => {
      const capabilities = { ...s.unitCapabilitiesByEpisode[key] };
      delete capabilities[unitId];
      return {
        selectedUnitId: s.selectedUnitId === unitId ? null : s.selectedUnitId,
        unitsByEpisode: { ...s.unitsByEpisode, [key]: (s.unitsByEpisode[key] ?? []).filter((u) => u.unit_id !== unitId) },
        unitCapabilitiesByEpisode: { ...s.unitCapabilitiesByEpisode, [key]: capabilities },
      };
    });
    return get().loadUnits(projectName, episode);
  },

  moveUnit: async (projectName, episode, unitId, afterUnitId, revision) => {
    const { units, unit_capabilities, edit_result } = await API.moveReferenceVideoUnit(
      projectName,
      episode,
      unitId,
      afterUnitId,
      revision,
    );
    const key = referenceVideoCacheKey(projectName, episode);
    if (edit_result && (get().revisions[key] ?? 0) > edit_result.revision) return;
    invalidateInFlightLoads(key, set);
    set((s) => ({
      unitsByEpisode: { ...s.unitsByEpisode, [key]: units },
      revisions: { ...s.revisions, [key]: edit_result?.revision },
      unitCapabilitiesByEpisode: unit_capabilities
        ? { ...s.unitCapabilitiesByEpisode, [key]: unit_capabilities }
        : s.unitCapabilitiesByEpisode,
    }));
  },

  select: (unitId) => set({ selectedUnitId: unitId }),
}));
