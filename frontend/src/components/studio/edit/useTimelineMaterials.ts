import { useEffect, useState } from "react";
import { API } from "@/api";
import type { TimelineMaterial } from "@/types/edit-timeline";
import { errMsg } from "@/utils/async";

export function useTimelineMaterials(project: string, enabled: boolean, revision?: number) {
  const [items, setItems] = useState<TimelineMaterial[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  useEffect(() => {
    const onChange = (event: Event) => {
      const detail = (event as CustomEvent<string | undefined>).detail;
      if (!detail || detail === project) setReload((n) => n + 1);
    };
    window.addEventListener("project-materials-change", onChange);
    return () => window.removeEventListener("project-materials-change", onChange);
  }, [project]);

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    const { signal } = controller;
    API.listTimelineMaterials(project, signal).then(
      (materials) => {
        if (signal.aborted) return;
        setItems(materials);
        setError(null);
      },
      (reason: unknown) => {
        if (!signal.aborted) setError(errMsg(reason));
      },
    );
    return () => controller.abort();
  }, [project, enabled, revision, reload]);
  return { items, error };
}
