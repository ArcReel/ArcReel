import { useCallback, useMemo } from "react";
import { useTranslation } from "react-i18next";

import { SecondaryRailList } from "@/components/studio/shared/SecondaryRail";
import type { AgentMemoryScope } from "@/types/agent/agent-memory";

import { MemorySearchPanel } from "@/components/studio/shared/memory/MemorySearchPanel";
import { MemoryDetail, MemoryLoadState, useMemoryWorkspace } from "@/components/studio/shared/memory/MemoryWorkspace";
import { FileRowsSkeleton } from "../shared/StudioSkeleton";
import { AgentProfileStatusRow } from "./AgentProfileStatusRow";
import { TabHeader } from "./SettingsBlock";
import { MEMORY_FILE_PARAM } from "@/app-routes";

/** pageHref：记忆分页自身的地址（不含查询参数外的文件选择）。 */
export function ProjectMemoryCard({ projectName, pageHref }: { projectName: string; pageHref: string }) {
  const { t } = useTranslation("dashboard");
  const scope = useMemo<AgentMemoryScope>(() => ({ level: "project", projectName }), [projectName]);
  const hrefFor = useCallback(
    (file: string) => {
      const url = new URL(pageHref, "http://memory.invalid");
      url.searchParams.set(MEMORY_FILE_PARAM, file);
      return `${url.pathname}${url.search}`;
    },
    [pageHref],
  );
  const workspace = useMemoryWorkspace(scope, hrefFor);

  return (
    <>
      <TabHeader title={t("agent_memory_project_title")} description={t("agent_memory_project_desc")} />
      <AgentProfileStatusRow projectName={projectName} />
      {workspace.error !== null && <MemoryLoadState workspace={workspace} />}
      {workspace.overview === null && workspace.error === null && <FileRowsSkeleton />}
      {workspace.overview !== null && (
        <div className="surface-island flex flex-wrap items-start gap-5 p-5">
          <nav aria-label={t("agent_memory_files")} className="w-52 shrink-0">
            <SecondaryRailList group={workspace.group} activeId={workspace.activeId} replace />
          </nav>
          <div className="sticky top-6 flex min-w-0 flex-1 flex-col gap-4">
            <MemorySearchPanel workspace={workspace} layout="flow" />
            <MemoryDetail workspace={workspace} layout="flow" />
          </div>
        </div>
      )}
    </>
  );
}
