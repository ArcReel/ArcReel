import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

import { API } from "@/api";
import { AgentChoice } from "@/components/studio/system-settings/agent/AgentChoice";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import type { ProjectSummary } from "@/types";
import { errMsg } from "@/utils/async";
import { CredentialsSection } from "./agent/CredentialsSection";
import { Link } from "wouter";
import { settingsSectionPath, type SettingsSection } from "@/app-routes";
import { SkillWorkspace } from "../shared/skills/SkillWorkspace";
import { MemoryWorkspace } from "../shared/memory/MemoryWorkspace";
import { McpServersSection } from "@/components/studio/system-settings/agent/McpServersSection";
import { AgentCliSection } from "./agent/AgentCliSection";
import { ExternalAgentSection } from "./agent-access/ExternalAgentSection";
import { SettingCard, SettingRow } from "./SettingRows";
import { useInUseHarnessUpdates } from "@/stores/harness-status-store";
import { SubnavPage, type SubnavItem } from "./SettingsSubnav";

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
    <SubnavPage label={t("settings_nav_agent")} items={items} active={active}>
      {active === "arcreel-agent" && <CredentialsSection />}
      {active === "agent-harness" && (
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
      )}
      {active === "mcp-servers" && <McpSettings />}
      {active === "agent-memory" && <MemoryWorkspace scope={{ level: "user" }} />}
      {active === "agent-skills" && <SkillWorkspace />}
      {active === "external-agent" && <ExternalAgentSection focusTokens={section === "access-tokens"} />}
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
