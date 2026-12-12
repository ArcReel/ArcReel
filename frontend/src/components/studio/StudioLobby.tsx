import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "wouter";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { useStudioGlassScope } from "@/studio-glass";
import type { ProjectSummary } from "@/types";
import { errMsg, isAbortError } from "@/utils/async";
import { studioProjectPath } from "./studio-location";

/**
 * 新工作台大厅挂载位（G1 #4510 在此落地玻璃顶栏、搜索与新建项目）。
 * 大厅不显示项目侧栏；目前只列出项目作为进入新工作台的入口。
 */
export function StudioLobby() {
  useStudioGlassScope();
  const { t } = useTranslation("dashboard");
  const [result, setResult] = useState<{ projects: ProjectSummary[] } | { error: string } | null>(null);
  const projects = result && "projects" in result ? result.projects : null;
  useEffect(() => {
    if (result !== null) return;
    const controller = new AbortController();
    API.listProjects({ signal: controller.signal })
      .then((res) => {
        if (!controller.signal.aborted) setResult(res);
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted && !isAbortError(error)) setResult({ error: errMsg(error) });
      });
    return () => controller.abort();
  }, [result]);

  return (
    <div className="surface-canvas flex h-dvh flex-col gap-2 overflow-hidden p-2">
      <header className="glass-surface flex h-12 shrink-0 items-center rounded-xl px-4">
        <h1 className="text-sm font-semibold">{t("studio_lobby_title")}</h1>
      </header>
      <main className="surface-island min-h-0 flex-1 relative overflow-y-auto p-4">
        {result === null ? <p role="status" className="text-sm text-muted-foreground">{t("loading_projects")}</p> : null}
        {result && "error" in result ? (
          <div className="flex flex-col items-start gap-2">
            <p role="alert" className="text-sm wrap-break-word text-destructive">{t("lobby_load_failed", { message: result.error })}</p>
            <Button variant="outline" size="sm" onClick={() => setResult(null)}>{t("common:retry")}</Button>
          </div>
        ) : null}
        {projects?.length === 0 ? <p className="text-sm text-muted-foreground">{t("studio_lobby_empty")}</p> : null}
        <ul className="grid grid-cols-[repeat(auto-fill,minmax(14rem,1fr))] gap-3">
          {projects?.map((project) => (
            <li key={project.name}>
              <Link
                href={studioProjectPath(project.name)}
                className="surface-raised block truncate p-3 text-sm font-medium outline-none focus-visible:ring-3 focus-visible:ring-ring/50"
              >
                {project.title || project.name}
              </Link>
            </li>
          ))}
        </ul>
      </main>
    </div>
  );
}
