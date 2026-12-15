import { lazy, Suspense, useState } from "react";
import { Bot, Clapperboard, ScanSearch, NotebookPen } from "lucide-react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { useAssistantStore } from "@/stores/assistant-store";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { useStudio, useStudioAgent, useStudioProject } from "../studio-context";
import { AgentOptionsSkeleton } from "../shared/StudioSkeleton";

const ConnectionForm = lazy(async () => ({
  default: (await import("@/components/agent-settings/AddCredentialModal")).AddCredentialModal,
}));

export function AgentEmptyState() {
  const { t } = useTranslation("dashboard");
  const project = useStudioProject();
  const { location } = useStudio();
  const agent = useStudioAgent();
  const [setup, setSetup] = useState(false);
  const missing = useConfigStatusStore(s => s.initialized && !s.isEmbeddedAgentConfigured);
  const prefill = useAssistantStore(s => s.setInput);
  const starters = [
    { icon: NotebookPen, prompt: project?.episodes?.length ? t("agent_review_script") : t("agent_plan_story") },
    { icon: ScanSearch, prompt: t("agent_review_assets") },
    { icon: Clapperboard, prompt: location.selection?.kind === "shot" ? t("agent_review_shot") : t("agent_next_step") },
  ];
  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto px-5 py-4">
      <div className="my-auto space-y-3">
        <Bot aria-hidden className="size-6 text-primary" />
        <h3 className="text-base font-semibold wrap-anywhere">{project?.title || location.project}</h3>
        {missing && <div className="surface-well space-y-2 rounded-xl p-3">
          <p className="text-sm">{t("agent_setup_hint")}</p>
          <Button size="sm" onClick={() => setSetup(true)}>{t("agent_setup")}</Button>
          {setup && <Suspense fallback={<AgentOptionsSkeleton />}>
            <ConnectionForm open onClose={() => setSetup(false)} onSubmit={async request => {
              const connection = await API.createAgentConnection({ ...request, activate: true });
              await agent.updateSessionConfig({ source_kind: "direct", connection_id: connection.id, model: connection.model });
              await useConfigStatusStore.getState().refresh();
              setSetup(false);
            }} />
          </Suspense>}
        </div>}
        <div className="flex flex-col gap-2">
          {starters.map(({ icon: Icon, prompt }) => (
            <button key={prompt} type="button" onClick={() => prefill(prompt)}
              className="surface-well flex items-start gap-2.5 rounded-xl p-3 text-left text-sm leading-relaxed transition-colors hover:text-primary focus-visible:ring-2 focus-visible:ring-ring">
              <Icon aria-hidden className="mt-0.5 size-4 shrink-0 text-primary" />{prompt}
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}
