import { create } from "zustand";
import { useAuthStore } from "./auth-store";
import { API } from "@/api";
import type { EndpointConstraints, EndpointDescriptor, ImageCap, MediaType } from "@/types";
import { reportNonAbortError } from "@/utils/async";

export type { EndpointConstraints };

export interface EndpointPath {
  method: string;
  path: string;
}

interface EndpointCatalogState {
  endpoints: EndpointDescriptor[];
  endpointToMediaType: Record<string, MediaType>;
  endpointPaths: Record<string, EndpointPath>;
  endpointToImageCapabilities: Record<string, ImageCap[]>;
  endpointToEndImageCapable: Record<string, boolean>;
  endpointToImageUrlSupported: Record<string, boolean>;
  endpointConstraints: Record<string, EndpointConstraints>;
  loading: boolean;
  initialized: boolean;
  fetch: () => Promise<void>;
  refresh: () => Promise<void>;
  refreshAfterWrite: (key: string) => Promise<boolean>;
}

function deriveMaps(endpoints: EndpointDescriptor[]): {
  endpointToMediaType: Record<string, MediaType>;
  endpointPaths: Record<string, EndpointPath>;
  endpointToImageCapabilities: Record<string, ImageCap[]>;
  endpointToEndImageCapable: Record<string, boolean>;
  endpointToImageUrlSupported: Record<string, boolean>;
  endpointConstraints: Record<string, EndpointConstraints>;
} {
  const endpointToMediaType: Record<string, MediaType> = {};
  const endpointPaths: Record<string, EndpointPath> = {};
  const endpointToImageCapabilities: Record<string, ImageCap[]> = {};
  const endpointToEndImageCapable: Record<string, boolean> = {};
  const endpointToImageUrlSupported: Record<string, boolean> = {};
  const endpointConstraints: Record<string, EndpointConstraints> = {};
  for (const e of endpoints) {
    endpointToMediaType[e.key] = e.media_type;
    endpointPaths[e.key] = { method: e.request_method, path: e.request_path_template };
    if (e.image_capabilities) {
      endpointToImageCapabilities[e.key] = e.image_capabilities;
    }
    endpointToEndImageCapable[e.key] = e.end_image_capable;
    endpointToImageUrlSupported[e.key] = Boolean(e.image_url_input_supported);
    endpointConstraints[e.key] = {
      sizeFixed: e.size_fixed,
      durationFixed: e.duration_fixed,
      durationFrameRateMissing: e.duration_frame_rate_missing,
      durationTierEmpty: e.duration_tier_empty,
      nativeResolution: e.native_resolution,
    };
  }
  return {
    endpointToMediaType,
    endpointPaths,
    endpointToImageCapabilities,
    endpointToEndImageCapable,
    endpointToImageUrlSupported,
    endpointConstraints,
  };
}

export const useEndpointCatalogStore = create<EndpointCatalogState>((set, get, store) => {
  let inFlight: Promise<EndpointDescriptor[] | undefined> | null = null;

  useAuthStore.subscribe((state, previous) => {
    if (state.sessionVersion === previous.sessionVersion) return;
    inFlight = null;
    set(store.getInitialState(), true);
  });

  async function readCatalog() {
    const { sessionVersion } = useAuthStore.getState();
    set({ loading: true });
    try {
      const { endpoints } = await API.listEndpointCatalog();
      if (sessionVersion !== useAuthStore.getState().sessionVersion) return;
      set({ endpoints, ...deriveMaps(endpoints), initialized: true });
      return endpoints;
    } catch (err) {
      reportNonAbortError("endpoint-catalog:load", err);
    } finally {
      if (sessionVersion === useAuthStore.getState().sessionVersion) {
        inFlight = null;
        set({ loading: false });
      }
    }
  }

  const refresh = () => (inFlight ??= readCatalog());

  return {
    endpoints: [],
    endpointToMediaType: {},
    endpointPaths: {},
    endpointToImageCapabilities: {},
    endpointToEndImageCapable: {},
    endpointToImageUrlSupported: {},
    endpointConstraints: {},
    loading: false,
    initialized: false,

    fetch: async () => {
      if (!get().initialized) await refresh();
    },

    refresh: async () => {
      await refresh();
    },

    refreshAfterWrite: async (key) => {
      // 写入前开始的读取可能看不到新端点。同一轮等待期间的写入可共用下一次读取。
      const { sessionVersion } = useAuthStore.getState();
      if (inFlight) await inFlight;
      if (sessionVersion !== useAuthStore.getState().sessionVersion) return false;
      const endpoints = await refresh();
      if (sessionVersion !== useAuthStore.getState().sessionVersion) return false;
      if (endpoints?.some((item) => item.key === key)) return true;
      // 保留已有选项，重开模型选择时允许 fetch 再试。
      set({ initialized: false });
      return false;
    },
  };
});
