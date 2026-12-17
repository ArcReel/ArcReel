import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

import { API } from "@/api";
import { AgentChoice } from "@/components/studio/system-settings/agent/AgentChoice";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import type { ProjectSummary } from "@/types";
import { errMsg } from "@/utils/async";
import type { SettingsSection } from "@/app-routes";
import { AgentMemorySection } from "@/components/studio/system-settings/AgentMemorySection";
import { McpServersSection } from "@/components/studio/system-settings/agent/McpServersSection";
import { AgentConfigTab } from "./agent/AgentConfigTab";
import { AccessTokensSection } from "./agent-access/AccessTokensSection";
import { ExternalAgentSection } from "./agent-access/ExternalAgentSection";
import { SubnavPage, type SubnavItem } from "./SettingsSubnav";

export function AgentSettingsView({ section }: { section: SettingsSection }) {
  const { t } = useTranslation("dashboard");
  const items: SubnavItem[] = [
    { section: "arcreel-agent", label: t("settings_arcreel_agent"), tier: "full" },
    { section: "mcp-servers", label: t("settings_mcp_servers"), tier: "constrained" },
    { section: "agent-memory", label: t("settings_agent_memory"), tier: "bleed" },
    { section: "external-agent", label: t("settings_external_agent"), tier: "constrained" },
    { section: "access-tokens", label: t("settings_access_tokens"), tier: "constrained" },
  ];
  return (
    <SubnavPage label={t("settings_nav_agent")} items={items} active={section}>
      <AgentSectionContent section={section} />
    </SubnavPage>
  );
}

function AgentSectionContent({ section }: { section: SettingsSection }) {
  switch (section) {
    case "mcp-servers":
      return <McpSettings />;
    case "agent-memory":
      return <AgentMemorySection />;
    case "external-agent":
      return <ExternalAgentSection />;
    case "access-tokens":
      return <AccessTokensSection />;
    default:
      return <AgentConfigTab />;
  }
}

function McpSettings() {
  const { t } = useTranslation("dashboard");
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [scope, setScope] = useState("");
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
      <AgentChoice label={t("agent_mcp_scope")} value={scope}
        onChange={(next) => confirmLeave(() => setScope(next))}
        items={[
          { value: "", label: t("agent_mcp_choose") },
          { value: "instance", label: t("agent_mcp_instance") },
          ...projects.map(({ name, title }) => ({ value: `project:${name}`, label: title && title !== name ? `${title} · ${name}` : name })),
        ]} />
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {scope === "instance" && <McpServersSection key={scope} />}
      {project && <McpServersSection key={scope} scope="project" scopeId={project.name} />}
    </div>
  );
}
