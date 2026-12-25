import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "wouter";
import { ArrowRight, CheckCircle2 } from "lucide-react";
import { ROUTE_APP_STUDIO, settingsSectionPath } from "@/app-routes";
import { readSettingsReturnSource } from "@/components/studio/shared/return-to";
import { Button } from "@/components/ui/button";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { useOnboardingStore } from "@/stores/onboarding-store";
import { useProjectsStore } from "@/stores/projects-store";
import { getProjectDisplayName } from "@/utils/projects/project-display";

type Readiness = { provider: boolean; agent: boolean };

/** 设置页里的下一步提示：配置刚就绪时把创作者送回来源项目，或接到下一个里程碑，避免停在设置里流失。 */
export function SettingsNextStep({ page }: { page: "providers" | "agent" }) {
  const { t } = useTranslation("onboarding");
  const [, navigate] = useLocation();
  const [source] = useState(readSettingsReturnSource);
  const initialized = useConfigStatusStore((s) => s.initialized);
  const media = useConfigStatusStore((s) => s.availableMediaTypes);
  const agent = useConfigStatusStore((s) => s.isEmbeddedAgentConfigured);
  const live = useOnboardingStore((s) => s.seen === false || s.active);
  const progress = useOnboardingStore((s) => s.progress);
  const projects = useProjectsStore((s) => s.projects);
  const ready: Readiness = { provider: media.includes("image") || media.includes("video"), agent };

  const [baseline, setBaseline] = useState<Readiness | null>(null);
  if (initialized && baseline === null) setBaseline(ready);
  const becameReady = baseline !== null &&
    ((ready.provider && !baseline.provider) || (ready.agent && !baseline.agent));

  useEffect(() => {
    if (progress === null) void useOnboardingStore.getState().refreshProgress();
  }, [progress]);

  if (!initialized || !(live || becameReady)) return null;

  let body: string;
  let action: string;
  let go: () => void;
  if (source.kind === "project" && (page === "providers" ? ready.provider : ready.agent)) {
    const found = projects.find((item) => item.name === source.project);
    const title = found ? getProjectDisplayName(found.title, found.name) : source.project;
    body = t("next_return_body");
    action = t("next_return_action", { title });
    go = () => navigate(source.target);
  } else if (page === "providers" && ready.provider && !ready.agent) {
    body = t("next_agent_body");
    action = t("next_agent_action");
    go = () => navigate(settingsSectionPath("arcreel-agent"));
  } else if (page === "agent" && ready.agent && !ready.provider) {
    body = t("next_provider_body");
    action = t("next_provider_action");
    go = () => navigate(settingsSectionPath("providers"));
  } else if ((ready.provider || ready.agent) && progress && !progress.has_project) {
    body = t("next_project_body");
    action = t("next_project_action");
    go = () => {
      useOnboardingStore.getState().requestNewProject();
      navigate(ROUTE_APP_STUDIO);
    };
  } else {
    return null;
  }

  return (
    <section
      aria-label={t("next_label")}
      className="mx-4 mt-4 flex shrink-0 flex-wrap items-center gap-3 rounded-xl bg-primary/[0.06] px-4 py-3 text-sm ring-1 ring-primary/25 sm:mx-6"
    >
      <CheckCircle2 aria-hidden className="size-4 shrink-0 text-good" />
      <p role="status" className="min-w-0 flex-1 text-foreground">{body}</p>
      <Button size="sm" onClick={go}>
        {action}
        <ArrowRight aria-hidden data-icon="inline-end" />
      </Button>
    </section>
  );
}
