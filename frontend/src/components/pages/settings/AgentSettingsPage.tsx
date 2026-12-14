import { useTranslation } from "react-i18next";

import type { SettingsSection } from "@/app-routes";
import { AgentMemorySection } from "@/components/agent-memory/AgentMemorySection";
import { McpServersSection } from "@/components/agent-settings/McpServersSection";
import { AgentConfigTab } from "../AgentConfigTab";
import { AccessTokensSection } from "./agent-access/AccessTokensSection";
import { ExternalAgentSection } from "./agent-access/ExternalAgentSection";
import { SubnavPage, type SubnavItem } from "./SettingsSubnav";

/** 全局设置「Agent」页体（G4 #4514 整页替换的挂载点）：原样挂载现有分区。 */
export function AgentSettingsPage({ section }: { section: SettingsSection }) {
  const { t } = useTranslation("dashboard");
  const items: SubnavItem[] = [
    { section: "arcreel-agent", label: t("settings_arcreel_agent"), tier: "constrained" },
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
      return <McpServersSection />;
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
