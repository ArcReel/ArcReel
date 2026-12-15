import { useEffect, useMemo, useState } from "react";
import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import { useActiveResourceIds } from "@/stores/tasks-store";
import type { AssetSheetStatusRow } from "@/types";

export function useAssetSheetStatus(
  projectName: string,
  enabled = true,
  include?: "derivative_references",
) {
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

  // 重试或任务状态变化时，旧结果不能证明当前请求已完成。
  const request = useMemo(() => ({ projectName, include, revision, activeCount, enabled }),
    [projectName, include, revision, activeCount, enabled]);
  const [loaded, setLoaded] = useState<{ request: typeof request; rows: AssetSheetStatusRow[] }>();
  useEffect(() => {
    const { enabled, projectName, include } = request;
    if (!enabled || !projectName) return;
    const controller = new AbortController();
    void API.getAssetSheetStatus(projectName, { signal: controller.signal, include })
      .then((res) => {
        if (!controller.signal.aborted) setLoaded({ request, rows: res.assets });
      })
      .catch(() => { /* 保留上次的资产行，引用状态在本次读取成功前未知。 */ });
    return () => controller.abort();
  }, [request]);

  const rows = useMemo(() => {
    if (loaded?.request.projectName !== projectName || loaded.request.include !== include) return NO_ROWS;
    if (!include || loaded.request === request) return loaded.rows;
    return loaded.rows.map((row) => row.referenced === undefined ? row : { ...row, referenced: null });
  }, [loaded, projectName, include, request]);
  return { rows, loaded: loaded?.request === request };
}

const NO_ROWS: AssetSheetStatusRow[] = [];
