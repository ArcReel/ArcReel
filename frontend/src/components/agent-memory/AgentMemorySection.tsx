import { useTranslation } from "react-i18next";

import { settingsSectionPath } from "@/app-routes";
import { SecondaryRail } from "@/components/shared/master-detail/SecondaryRail";
import type { AgentMemoryScope } from "@/types/agent-memory";

import { MemorySearchPanel } from "./MemorySearchPanel";
import { MemoryDetail, MemoryLoadState, useMemoryWorkspace } from "./MemoryWorkspace";
import { MEMORY_FILE_PARAM } from "./memory-files";

const USER_SCOPE: AgentMemoryScope = { level: "user" };

function userMemoryHref(file: string): string {
  return settingsSectionPath("agent-memory", { [MEMORY_FILE_PARAM]: file });
}

export function AgentMemorySection() {
  const { t } = useTranslation("dashboard");
  const workspace = useMemoryWorkspace(USER_SCOPE, userMemoryHref);
  const loadState = <MemoryLoadState workspace={workspace} className="p-6" />;
  if (workspace.error !== null || workspace.overview === null) return loadState;

  return (
    <div className="flex min-h-0 min-w-0 flex-1">
      <SecondaryRail
        label={t("agent_memory_files")}
        groups={[workspace.group]}
        activeId={workspace.activeId}
        replace
      />
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        <MemorySearchPanel workspace={workspace} layout="pane" />
        <MemoryDetail workspace={workspace} layout="pane" />
      </div>
    </div>
  );
}
