import { useEffect, useMemo, useState } from "react";
import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import { useActiveResourceIds } from "@/stores/tasks-store";
import type { AssetSheetStatusRow } from "@/types";

export function useAssetSheetStatus(
  projectName: string,
  enabled = true,
  include?: "derivative_references",
): AssetSheetStatusRow[] {
  const [loaded, setLoaded] = useState<{
    projectName: string;
    include?: "derivative_references";
    revision: number;
    rows: AssetSheetStatusRow[];
  } | null>(null);
  const revision = useProjectsStore((s) =>
    include
      ? (s.projectSnapshotRevisions[projectName] ?? 0)
      : (s.assetRevisions[projectName] ?? s.projectSnapshotRevisions[projectName] ?? 0),
  );
  const activeCount =
    useActiveResourceIds("character", projectName).size +
    useActiveResourceIds("character_derivative", projectName).size +
    useActiveResourceIds("scene", projectName).size +
    useActiveResourceIds("prop", projectName).size +
    useActiveResourceIds("product", projectName).size;

  useEffect(() => {
    if (!enabled || !projectName) return;
    const controller = new AbortController();
    void API.getAssetSheetStatus(projectName, { signal: controller.signal, include })
      .then((res) => {
        if (!controller.signal.aborted) setLoaded({ projectName, include, revision, rows: res.assets ?? [] });
      })
      .catch(() => {
        if (include && !controller.signal.aborted) {
          setLoaded((prev) => prev?.projectName === projectName && prev.include === include
            ? { ...prev, rows: prev.rows.map((row) => row.referenced === undefined ? row : { ...row, referenced: null }) }
            : prev);
        }
      });
    return () => controller.abort();
  }, [enabled, projectName, include, revision, activeCount]);

  return useMemo(() => {
    if (loaded?.projectName !== projectName || loaded.include !== include) return NO_ROWS;
    if (!include || loaded.revision === revision) return loaded.rows;
    return loaded.rows.map((row) => row.referenced === undefined ? row : { ...row, referenced: null });
  }, [loaded, projectName, include, revision]);
}

const NO_ROWS: AssetSheetStatusRow[] = [];
