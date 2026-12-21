import { useState } from "react";

import type { AgentAuthMode, CreateAgentRequest } from "@/types/agent/agent-connection";

export function useCredentialForm(
  initial: Partial<CreateAgentRequest> | undefined,
  mode: "create" | "edit",
) {
  const authMode: AgentAuthMode = initial?.source_kind === "local_acp" ? "local_acp" : "oauth";
  const engineKind = initial?.engine_kind ?? (authMode === "local_acp" ? "acp" : "claude_code");
  const initialEffort = initial?.reasoning_effort ?? (mode === "create" ? "medium" : null);
  const [effort, setEffort] = useState(initialEffort);
  const [cliPath, setCliPath] = useState<string>(initial?.cli_path ?? "");
  const [cliArgs, setCliArgs] = useState<string[]>(initial?.cli_args ? [...initial.cli_args] : []);
  const [displayName, setDisplayName] = useState<string>(initial?.display_name ?? "");
  const [model, setModel] = useState<string>(initial?.model ?? "");

  const [models, setModels] = useState<string[]>(initial?.models ?? []);

  const isDirty =
    effort !== initialEffort ||
    cliPath !== (initial?.cli_path ?? "") ||
    JSON.stringify(cliArgs) !== JSON.stringify(initial?.cli_args ?? []) ||
    displayName !== (initial?.display_name ?? "") ||
    JSON.stringify(models) !== JSON.stringify(initial?.models ?? []) ||
    model !== (initial?.model ?? "");

  const buildRequest = (): CreateAgentRequest => ({
    source_kind: authMode,
    reasoning_effort: effort,
    billing_mode: "subscription",
    engine_kind: authMode === "local_acp" ? "acp" : engineKind || "claude_code",
    display_name: displayName.trim() || undefined,
    cli_path: authMode === "local_acp" && cliPath.trim() ? cliPath.trim() : undefined,
    cli_args: authMode === "local_acp" ? cliArgs : undefined,
    models,
    model: model.trim() || undefined,
  });

  return {
    authMode,
    engineKind, effort, setEffort,
    cliPath,
    cliArgs,
    displayName,
    model,
    models,
    setModels,
    setCliPath,
    setCliArgs,
    setDisplayName,
    setModel,
    isDirty,
    buildRequest,
  };
}
