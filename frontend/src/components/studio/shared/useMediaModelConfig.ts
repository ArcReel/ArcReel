import { useEffect, useState } from "react";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import type { ProjectData, SystemConfigOptions, SystemConfigSettings } from "@/types";

type MediaModelConfig = { options: SystemConfigOptions; settings: SystemConfigSettings };
let configCache: { revision: number; promise: Promise<MediaModelConfig | null> } | null = null;

/** 镜头模型沿用项目设置里的同一份可选模型与默认配置。成功结果按模型配置修订缓存；失败不缓存，换镜即重读。 */
export function useMediaModelConfig(shotId: string | null) {
  const revision = useAppStore((s) => s.capabilitiesRevision);
  const [config, setConfig] = useState<MediaModelConfig | null>();
  useEffect(() => {
    if (!shotId) return;
    if (configCache?.revision !== revision) {
      const promise = API.getSystemConfig()
        .then((res) => ({ options: res.options, settings: res.settings }))
        .catch(() => {
          // 旧请求的失败不能使更新的配置失效。
          if (configCache?.promise === promise) configCache = null;
          return null;
        });
      configCache = { revision, promise };
    }
    let live = true;
    void configCache.promise.then((value) => {
      if (live) setConfig(value);
    });
    return () => {
      live = false;
    };
  }, [revision, shotId]);
  return config;
}

export function mediaModelLabel(model: string, options?: SystemConfigOptions): string {
  return options?.model_names?.[model] || model.slice(model.lastIndexOf("/") + 1);
}

export function defaultMediaModel(
  media: "image" | "video",
  project: ProjectData | null | undefined,
  settings: SystemConfigSettings | undefined,
  reference: boolean,
  hasRefs: boolean,
): string {
  if (media === "video") {
    return (
      (reference ? project?.video_provider_r2v : project?.video_provider_i2v) ||
      project?.video_backend ||
      (reference ? settings?.default_video_backend_r2v : settings?.default_video_backend_i2v) ||
      settings?.default_video_backend ||
      ""
    );
  }
  return (
    (hasRefs ? project?.image_provider_i2i : project?.image_provider_t2i) ||
    project?.default_image_backend ||
    project?.image_backend ||
    (hasRefs ? settings?.default_image_backend_i2i : settings?.default_image_backend_t2i) ||
    settings?.default_image_backend ||
    ""
  );
}
