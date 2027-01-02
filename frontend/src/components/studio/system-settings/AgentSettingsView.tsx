import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

import { API } from "@/api";
import { LazyBoundary } from "@/components/shared/LazyBoundary";
import { AgentChoice } from "@/components/studio/system-settings/agent/AgentChoice";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import type { ProjectSummary } from "@/types";
import { errMsg } from "@/utils/async";
import { lazyNamed } from "@/utils/lazy-component";
import { CredentialsSection } from "./agent/CredentialsSection";
import { Link } from "wouter";
import { settingsSectionPath, type SettingsSection } from "@/app-routes";
import { FileRowsSkeleton } from "../shared/StudioSkeleton";
import { SettingCard, SettingRow } from "./SettingRows";
import { useInUseHarnessUpdates } from "@/stores/harness-status-store";
import { SubnavPage, type SubnavItem } from "./SettingsSubnav";

const SkillWorkspace = lazyNamed(() => import("../shared/skills/SkillWorkspace"), "SkillWorkspace");
const MemoryWorkspace = lazyNamed(() => import("../shared/memory/MemoryWorkspace"), "MemoryWorkspace");
const McpServersSection = lazyNamed(() => import("@/components/studio/system-settings/agent/McpServersSection"), "McpServersSection");
const AgentCliSection = lazyNamed(() => import("./agent/AgentCliSection"), "AgentCliSection");
const ExternalAgentSection = lazyNamed(() => import("./agent-access/ExternalAgentSection"), "ExternalAgentSection");

function preloadAgentSection(section: SettingsSection) {
  if (section === "agent-harness") AgentCliSection.preload();
  else if (section === "mcp-servers") McpServersSection.preload();
  else if (section === "agent-memory") MemoryWorkspace.preload();
  else if (section === "agent-skills") SkillWorkspace.preload();
  else if (section === "external-agent" || section === "access-tokens") ExternalAgentSection.preload();
}

export function AgentSettingsView({ section }: { section: SettingsSection }) {
  const { t } = useTranslation("dashboard");
  const inUseUpdates = useInUseHarnessUpdates();
  const active = section === "access-tokens" ? "external-agent" : section;
  const items: SubnavItem[] = [
    { section: "arcreel-agent", label: t("settings_arcreel_agent"), tier: "full" },
    { section: "agent-harness", label: "Harness", tier: "constrained", infoBadgeCount: inUseUpdates.length },
    { section: "mcp-servers", label: t("settings_mcp_servers"), tier: "constrained" },
    { section: "agent-memory", label: t("settings_agent_memory"), tier: "constrained" },
    { section: "agent-skills", label: t("settings_agent_skills"), tier: "constrained" },
    { section: "external-agent", label: t("settings_external_agent"), tier: "constrained" },
  ];
  return (
    <SubnavPage label={t("settings_nav_agent")} items={items} active={active} onPrefetch={preloadAgentSection}>
      {active === "arcreel-agent" && <CredentialsSection />}
      {active === "agent-harness" && (
        <LazyBoundary variant="pane" fallback={<FileRowsSkeleton />}>
          <div className="flex flex-col gap-6">
            <AgentCliSection />
            <SettingCard title={t("auxiliary_text_section_title")}>
              <SettingRow label={<span className="text-sm text-muted-foreground">{t("auxiliary_text_hint")}</span>}>
                <Link className="text-sm font-medium text-primary hover:underline" href={settingsSectionPath("default-models")}>
                  {t("settings_default_models")} →
                </Link>
              </SettingRow>
            </SettingCard>
          </div>
        </LazyBoundary>
      )}
      {active === "mcp-servers" && (
        <LazyBoundary variant="pane" fallback={<FileRowsSkeleton />}>
          <McpSettings />
        </LazyBoundary>
      )}
      {active === "agent-memory" && (
        <LazyBoundary variant="pane" fallback={<FileRowsSkeleton />}>
          <MemoryWorkspace scope={{ level: "user" }} />
        </LazyBoundary>
      )}
      {active === "agent-skills" && (
        <LazyBoundary variant="pane" fallback={<FileRowsSkeleton />}>
          <SkillWorkspace />
        </LazyBoundary>
      )}
      {active === "external-agent" && (
        <LazyBoundary variant="pane" fallback={<FileRowsSkeleton />}>
          <ExternalAgentSection focusTokens={section === "access-tokens"} />
        </LazyBoundary>
      )}
    </SubnavPage>
  );
}

function McpSettings() {
  const { t } = useTranslation("dashboard");
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [scope, setScope] = useState("instance");
  const [error, setError] = useState("");
  const confirmLeave = useConfirmLeave();
  useEffect(() => {
    const controller = new AbortController();
    API.listProjects({ signal: controller.signal }).then(
      (response) => { if (!controller.signal.aborted) setProjects(response.projects); },
      (err: unknown) => { if (!controller.signal.aborted) setError(errMsg(err)); },
    );
    return () => controller.abort();
  }, []);
  const project = projects.find((item) => `project:${item.name}` === scope);
  return (
    <div className="flex flex-col gap-5">
      <h2 className="text-xl font-semibold tracking-tight">{t("settings_mcp_servers")}</h2>
      <AgentChoice label={t("agent_mcp_scope")} value={scope}
        onChange={(next) => confirmLeave(() => setScope(next))}
        items={[
          { value: "instance", label: t("agent_mcp_instance") },
          ...projects.map(({ name, title }) => ({ value: `project:${name}`, label: title && title !== name ? `${title} · ${name}` : name })),
        ]} />
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {scope === "instance" && <McpServersSection key={scope} />}
      {project && <McpServersSection key={scope} scope="project" scopeId={project.name} />}
    </div>
  );
}
