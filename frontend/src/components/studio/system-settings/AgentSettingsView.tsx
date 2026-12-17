import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

import { API } from "@/api";
import { AgentChoice } from "@/components/studio/system-settings/agent/AgentChoice";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import type { ProjectSummary } from "@/types";
import { errMsg } from "@/utils/async";
import { useLocation } from "wouter";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { CredentialsSection } from "./agent/CredentialsSection";
import { settingsSectionPath, type SettingsSection } from "@/app-routes";
import { AgentMemorySection } from "@/components/studio/system-settings/AgentMemorySection";
import { McpServersSection } from "@/components/studio/system-settings/agent/McpServersSection";
import { AgentConfigTab } from "./agent/AgentConfigTab";
import { ExternalAgentSection } from "./agent-access/ExternalAgentSection";
import { SubnavPage, type SubnavItem } from "./SettingsSubnav";

export function AgentSettingsView({ section }: { section: SettingsSection }) {
  const { t } = useTranslation("dashboard");
  const tools = section === "mcp-servers" || section === "agent-memory" || section === "agent-tools-memory";
  const active = tools ? "agent-tools-memory" : section === "access-tokens" ? "external-agent" : section;
  const [, navigate] = useLocation();
  const items: SubnavItem[] = [
    { section: "arcreel-agent", label: t("settings_arcreel_agent"), tier: "constrained" },
    { section: "agent-harness", label: "Harness", tier: "constrained" },
    { section: "agent-tools-memory", label: t("agent_tools_memory"), tier: "bleed" },
    { section: "external-agent", label: t("settings_external_agent"), tier: "constrained" },
  ];
  return (
    <SubnavPage label={t("settings_nav_agent")} items={items} active={active}>
      {tools ? <>
        <div className="shrink-0 overflow-x-auto p-3">
          <SegmentedControl label={t("agent_tools_memory")} options={[
            { value: "mcp-servers", label: t("settings_mcp_servers") },
            { value: "agent-memory", label: t("settings_agent_memory") },
          ] as const} value={section === "agent-memory" ? section : "mcp-servers"}
            onChange={(value) => navigate(settingsSectionPath(value), { replace: true })} />
        </div>
        {section === "agent-memory" ? <AgentMemorySection /> : (
          <div className="relative min-h-0 flex-1 overflow-y-auto p-4">
            <div className="mx-auto max-w-3xl"><McpSettings /></div>
          </div>
        )}
      </> : active === "external-agent" ? <ExternalAgentSection focusTokens={section === "access-tokens"} />
        : active === "agent-harness" ? <AgentConfigTab /> : <CredentialsSection />}
    </SubnavPage>
  );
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
