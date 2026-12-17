import { useTranslation } from "react-i18next";

import { MEMORY_FILE_PARAM, settingsSectionPath } from "@/app-routes";
import { SecondaryRail } from "@/components/studio/shared/SecondaryRail";
import type { AgentMemoryScope } from "@/types/agent/agent-memory";

import { MemorySearchPanel } from "../shared/memory/MemorySearchPanel";
import { MemoryDetail, MemoryLoadState, useMemoryWorkspace } from "../shared/memory/MemoryWorkspace";

const USER_SCOPE: AgentMemoryScope = { level: "user" };

function userMemoryHref(file: string): string {
  return settingsSectionPath("agent-memory", { [MEMORY_FILE_PARAM]: file });
}

export function AgentMemorySection() {
  const { t } = useTranslation("dashboard");
  const workspace = useMemoryWorkspace(USER_SCOPE, userMemoryHref);
  const loadState = <MemoryLoadState workspace={workspace} className="p-6" />;
  if (workspace.overview === null) return loadState;

  return (
    <div className="flex min-h-0 min-w-0 flex-1">
      <SecondaryRail
        label={t("agent_memory_files")}
        groups={[workspace.group]}
        activeId={workspace.activeId}
        replace
      />
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        {loadState}
        <MemorySearchPanel workspace={workspace} layout="pane" />
        <MemoryDetail workspace={workspace} layout="pane" />
      </div>
    </div>
  );
}
