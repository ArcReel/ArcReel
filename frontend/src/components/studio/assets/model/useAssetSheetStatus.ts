import { useEffect, useMemo, useState } from "react";
import { API } from "@/api";
import { useProjectsStore, workspaceRequestRevision } from "@/stores/projects-store";
import { useActiveResourceIds } from "@/stores/tasks-store";
import type { AssetSheetStatusRow } from "@/types";

export function useAssetSheetStatus(
  projectName: string,
  enabled = true,
  include?: "appearances",
) {
  const revision = useProjectsStore((s) =>
    include
      ? workspaceRequestRevision(s, projectName)
      : (s.assetRevisions[projectName] ?? s.projectSnapshotRevisions[projectName] ?? 0),
  );
  const activeCount =
    useActiveResourceIds("character", projectName).size +
    useActiveResourceIds("character_derivative", projectName).size +
    useActiveResourceIds("character_view", projectName).size +
    useActiveResourceIds("character_view_pack", projectName).size +
    useActiveResourceIds("scene_derivative", projectName).size +
    useActiveResourceIds("scene", projectName).size +
    useActiveResourceIds("prop", projectName).size +
    useActiveResourceIds("product", projectName).size;

  // 重试或任务状态变化时，旧结果不能证明当前请求已完成。
  const [attempt, setAttempt] = useState(0);
  const request = useMemo(() => ({ projectName, include, revision, activeCount, enabled, attempt }),
    [projectName, include, revision, activeCount, enabled, attempt]);
  const [failed, setFailed] = useState<typeof request>();
  const [loaded, setLoaded] = useState<{ request: typeof request; rows: AssetSheetStatusRow[] }>();
  useEffect(() => {
    const { enabled, projectName, include } = request;
    if (!enabled || !projectName) return;
    const controller = new AbortController();
    void API.getAssetSheetStatus(projectName, { signal: controller.signal, include })
      .then((res) => {
        if (!controller.signal.aborted) setLoaded({ request, rows: res.assets });
      })
      .catch(() => { if (!controller.signal.aborted) setFailed(request); });
    return () => controller.abort();
  }, [request]);

  const rows = useMemo(() => {
    if (loaded?.request.projectName !== projectName || loaded.request.include !== include) return NO_ROWS;
    if (!include || loaded.request === request) return loaded.rows;
    return loaded.rows.map(row => ({
      ...row, referenced: row.derivative ? null : undefined, appearances: null,
    }));
  }, [loaded, projectName, include, request]);
  const retry = failed === request ? () => setAttempt(n => n + 1) : undefined;
  return { rows, loaded: loaded?.request === request, retry };
}

const NO_ROWS: AssetSheetStatusRow[] = [];
