import { Terminal } from "lucide-react";
import type { Agent } from "@/types/agent/agent-connection";
import Antigravity from "@lobehub/icons/es/Antigravity/components/Mono";
import Claude from "@lobehub/icons/es/Claude/components/Color";
import Codex from "@lobehub/icons/es/Codex/components/Color";
import Pi from "@lobehub/icons/es/Pi/components/Mono";
import { ProviderIcon } from "@/components/shared/model-config/ProviderIcon";

export const oauthEngines = [
  { kind: "claude_code", name: "Claude Code", Icon: Claude, plan: "agent_oauth_claude_plan" },
  { kind: "codex", name: "Codex", Icon: Codex, plan: "agent_oauth_codex_plan" },
  { kind: "acp", name: "Antigravity", Icon: Antigravity, plan: "agent_oauth_antigravity_plan" },
];
export const harnesses = [...oauthEngines, { kind: "pi", name: "Pi", Icon: Pi }];

export function agentHarness(agent: Agent) {
  if (agent.engine_kind === "acp" && agent.preset_id !== "antigravity") return;
  return harnesses.find(h => h.kind === agent.engine_kind);
}

export function AgentIcon({ agent, className }: { agent: Agent; className: string }) {
  const Icon = agentHarness(agent)?.Icon ?? Terminal;
  return agent.provider_id ? <ProviderIcon providerId={agent.provider_id} className={className} />
    : <Icon aria-hidden className={className} />;
}
