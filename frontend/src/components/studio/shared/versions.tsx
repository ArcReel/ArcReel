import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { API, type FileUrlOptions, type FileUrlWidth, type VersionInfo } from "@/api";
import { Button } from "@/components/ui/button";
import { useTasksStore } from "@/stores/tasks-store";
import { useProjectsStore } from "@/stores/projects-store";

function appendWidth(url: string, width?: FileUrlWidth): string {
  if (width == null || url.startsWith("data:") || url.startsWith("blob:")) return url;
  const [base, hash = ""] = url.split("#", 2);
  const [path, query = ""] = base.split("?", 2);
  const params = new URLSearchParams(query);
  params.set("w", String(width));
  return `${path}?${params.toString()}${hash ? `#${hash}` : ""}`;
}

export function versionUrl(project: string, info?: VersionInfo, options: FileUrlOptions = {}) {
  if (info?.file) return API.getFileUrl(project, info.file, info.version, options);
  return info?.file_url ? appendWidth(info.file_url, options.width) : null;
}

export function useVersions(project: string, resource: string, id: string | null, enabled = true) {
  const [state, setState] = useState<{ key: string; list: VersionInfo[] | null } | null>(null);
  const [attempt, setAttempt] = useState(0);
  const key = `${project}:${resource}:${id}`;
  // A failed sibling does not write a project revision.
  const failures = useTasksStore(s => Array.from(s.rowsById.values())
    .filter(task => task.project_name === project && task.resource_id === id && (task.status === "failed" || task.status === "cancelled"))
    .map(task => task.task_id).join(","));
  const revision = useProjectsStore((s) => s.projectSnapshotRevisions[project]);
  useEffect(() => {
    if (!enabled || !id) return;
    const controller = new AbortController();
    API.getVersions(project, resource, id, { signal: controller.signal })
      .then((res) => {
        if (!controller.signal.aborted) setState({ key, list: [...res.versions].sort((x, y) => y.version - x.version) });
      })
      .catch(() => {
        if (!controller.signal.aborted) setState({ key, list: null });
      });
    return () => controller.abort();
  }, [enabled, id, key, project, resource, revision, failures, attempt]);
  const current = state?.key === key ? state : null;
  const retry = current?.list === null ? () => {
    setState(null);
    setAttempt((n) => n + 1);
  } : undefined;
  return { list: current?.list, retry, refresh: () => setAttempt(n => n + 1) };
}

export function VersionReadFailure({ retry }: { retry: () => void }) {
  const { t } = useTranslation("dashboard");
  return (
    <div role="alert" className="flex items-center gap-2 text-sm">
      {t("history_versions")} · {t("common:load_failed")}
      <Button size="sm" variant="secondary" onClick={retry}>{t("common:retry")}</Button>
    </div>
  );
}

export function useActiveCandidateGroup(project: string, taskType: string, id: string) {
  return useTasksStore(s => {
    for (const key of s.activeTaskIds) {
      const task = s.rowsById.get(key);
      if (task?.project_name === project && task.task_type === taskType && task.resource_id === id) {
        return task.candidate_group_id;
      }
    }
    return undefined;
  });
}
