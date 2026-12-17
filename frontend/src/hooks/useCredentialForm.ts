import { useState } from "react";

import type { AgentAuthMode, CreateAgentConnectionRequest } from "@/types/agent/agent-connection";

export function useCredentialForm(
  initial: Partial<CreateAgentConnectionRequest> | undefined,
) {
  const authMode: AgentAuthMode = initial?.auth_mode === "local_acp" ? "local_acp" : "oauth";
  const engineKind = initial?.engine_kind ?? (authMode === "local_acp" ? "acp" : "claude_code");
  const [presetId, setPresetId] = useState<string>(initial?.preset_id ?? "");
  const [cliPath, setCliPath] = useState<string>(initial?.cli_path ?? "");
  const [cliArgs, setCliArgs] = useState<string[]>(initial?.cli_args ? [...initial.cli_args] : []);
  const [displayName, setDisplayName] = useState<string>(initial?.display_name ?? "");
  const [model, setModel] = useState<string>(initial?.model ?? "");

  const [models, setModels] = useState<string[]>(initial?.models ?? []);

  const isDirty = (init: Partial<CreateAgentConnectionRequest> | undefined): boolean =>
    presetId !== (init?.preset_id ?? "") ||
    cliPath !== (init?.cli_path ?? "") ||
    JSON.stringify(cliArgs) !== JSON.stringify(init?.cli_args ?? []) ||
    displayName !== (init?.display_name ?? "") ||
    JSON.stringify(models) !== JSON.stringify(init?.models ?? []) ||
    model !== (init?.model ?? "");

  const buildRequest = (): CreateAgentConnectionRequest => ({
    auth_mode: authMode,
    billing_mode: "subscription",
    engine_kind: authMode === "local_acp" ? "acp" : engineKind || "claude_code",
    preset_id: presetId || undefined,
    display_name: displayName.trim() || undefined,
    cli_path: authMode === "local_acp" && cliPath.trim() ? cliPath.trim() : undefined,
    cli_args: authMode === "local_acp" ? cliArgs : undefined,
    models,
    model: model.trim() || undefined,
  });

  return {
    authMode,
    engineKind,
    presetId,
    cliPath,
    cliArgs,
    displayName,
    model,
    models,
    setModels,
    setPresetId,
    setCliPath,
    setCliArgs,
    setDisplayName,
    setModel,
    isDirty,
    buildRequest,
  };
}
