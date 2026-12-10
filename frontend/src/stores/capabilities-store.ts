import { useAppStore } from "./app-store";

interface CapabilitiesState {
  revision: number;
  invalidate: () => void;
}

function getCapabilitiesSnapshot(): CapabilitiesState {
  const state = useAppStore.getState();
  return {
    revision: state.capabilitiesRevision,
    invalidate: state.invalidateCapabilities,
  };
}

// 兼容垫片：模型能力失效计数器已合并至 useAppStore.capabilitiesRevision，
// 此处仅为 B 线冻结文件（useScriptReviewDraft）保留同源读取与失效入口。
function useCapabilitiesStoreImpl<T>(selector: (state: CapabilitiesState) => T): T {
  return useAppStore((s) =>
    selector({
      revision: s.capabilitiesRevision,
      invalidate: s.invalidateCapabilities,
    }),
  );
}

export const useCapabilitiesStore = Object.assign(useCapabilitiesStoreImpl, {
  getState: getCapabilitiesSnapshot,
});
