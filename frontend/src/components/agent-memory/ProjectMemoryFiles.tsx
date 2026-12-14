import { useCallback, useMemo } from "react";
import { useTranslation } from "react-i18next";

import { projectSettingsPath } from "@/app-routes";
import { SecondaryRailList } from "@/components/shared/master-detail/SecondaryRail";
import type { AgentMemoryScope } from "@/types/agent/agent-memory";

import { MemorySearchPanel } from "./MemorySearchPanel";
import { MemoryDetail, MemoryLoadState, useMemoryWorkspace } from "./MemoryWorkspace";
import { MEMORY_FILE_PARAM } from "./memory-files";

/** pageHref：记忆分页自身的地址（不含查询参数外的文件选择）；缺省为旧工作台的项目设置地址。 */
export function ProjectMemoryFiles({ projectName, pageHref }: { projectName: string; pageHref?: string }) {
  const { t } = useTranslation("dashboard");
  const scope = useMemo<AgentMemoryScope>(() => ({ level: "project", projectName }), [projectName]);
  const hrefFor = useCallback(
    (file: string) => {
      if (!pageHref) return projectSettingsPath(projectName, "memory", { [MEMORY_FILE_PARAM]: file });
      const url = new URL(pageHref, "http://memory.invalid");
      url.searchParams.set(MEMORY_FILE_PARAM, file);
      return `${url.pathname}${url.search}`;
    },
    [projectName, pageHref],
  );
  const workspace = useMemoryWorkspace(scope, hrefFor);
  const loadState = <MemoryLoadState workspace={workspace} />;
  if (workspace.overview === null) return loadState;

  return (
    <div className="flex items-start gap-6">
      <nav aria-label={t("agent_memory_files")} className="w-52 shrink-0">
        <SecondaryRailList group={workspace.group} activeId={workspace.activeId} replace />
      </nav>
      <div className="sticky top-6 flex min-w-0 flex-1 flex-col gap-4">
        {loadState}
        <MemorySearchPanel workspace={workspace} layout="flow" />
        <MemoryDetail workspace={workspace} layout="flow" />
      </div>
    </div>
  );
}
