import { Link } from "wouter";
import { BrandOrb } from "@/components/ui/orb";
import { Clapperboard, ScanSearch, NotebookPen } from "lucide-react";
import { useTranslation } from "react-i18next";
import { settingsSectionPath } from "@/app-routes";
import { Button } from "@/components/ui/button";
import { useAssistantStore } from "@/stores/assistant-store";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { useStudio, useStudioProject } from "../studio-context";

export function AgentEmptyState() {
  const { t } = useTranslation("dashboard");
  const project = useStudioProject();
  const { location } = useStudio();
  const missing = useConfigStatusStore(s => !s.isEmbeddedAgentConfigured);
  const prefill = useAssistantStore(s => s.setInput);
  const starters = [
    { icon: NotebookPen, prompt: project?.episodes?.length ? t("agent_review_script") : t("agent_plan_story") },
    { icon: ScanSearch, prompt: t("agent_review_assets") },
    { icon: Clapperboard, prompt: location.selection?.kind === "shot" ? t("agent_review_shot") : t("agent_next_step") },
  ];
  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto px-5 py-4">
      <div className="space-y-3">
        <BrandOrb />
        {missing ? <div className="surface-well space-y-2 rounded-xl p-3">
          <p className="text-sm max-md:text-balance">{t("agent_setup_hint")}</p>
          <Button size="sm" render={<Link href={"~" + settingsSectionPath("arcreel-agent")} />}>{t("settings_arcreel_agent")}</Button>
        </div> : <div className="flex flex-col gap-2">
          {starters.map(({ icon: Icon, prompt }) => (
            <button key={prompt} type="button" onClick={() => prefill(prompt)}
              className="surface-well flex items-start gap-2.5 rounded-xl p-3 text-left text-sm leading-relaxed transition-colors hover:text-primary focus-visible:ring-2 focus-visible:ring-ring">
              <Icon aria-hidden className="mt-0.5 size-4 shrink-0 text-primary" />{prompt}
            </button>
          ))}
        </div>}
      </div>
    </div>
  );
}
