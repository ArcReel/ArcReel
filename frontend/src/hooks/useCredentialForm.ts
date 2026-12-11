import { useState } from "react";

import type { AgentAuthMode, CreateAgentConnectionRequest } from "@/types/agent/agent-connection";

export interface CredentialForm {
  authMode: AgentAuthMode;
  engineKind: string;
  presetId: string;
  cliPath: string;
  cliArgs: string[];
  displayName: string;
  model: string;
  setAuthMode: (v: AgentAuthMode) => void;
  setEngineKind: (v: string) => void;
  setPresetId: (v: string) => void;
  setCliPath: (v: string) => void;
  setCliArgs: (v: string[]) => void;
  setDisplayName: (v: string) => void;
  setModel: (v: string) => void;
  isDirty: (initial: Partial<CreateAgentConnectionRequest> | undefined) => boolean;
  buildRequest: () => CreateAgentConnectionRequest;
}

export function useCredentialForm(
  initial: Partial<CreateAgentConnectionRequest> | undefined,
): CredentialForm {
  const initialAuthMode: AgentAuthMode = initial?.auth_mode === "local_acp" ? "local_acp" : "oauth";
  const [authMode, setAuthModeState] = useState<AgentAuthMode>(initialAuthMode);
  const [engineKind, setEngineKind] = useState<string>(
    initial?.engine_kind ?? (initialAuthMode === "local_acp" ? "acp" : "claude_code"),
  );
  const [presetId, setPresetId] = useState<string>(initial?.preset_id ?? "");
  const [cliPath, setCliPath] = useState<string>(initial?.cli_path ?? "");
  const [cliArgs, setCliArgs] = useState<string[]>(initial?.cli_args ? [...initial.cli_args] : []);
  const [displayName, setDisplayName] = useState<string>(initial?.display_name ?? "");
  const [model, setModel] = useState<string>(initial?.model ?? "");

  const setAuthMode = (next: AgentAuthMode) => {
    if (next === authMode) return;
    setAuthModeState(next);
    if (next === "local_acp") {
      setEngineKind("acp");
    } else {
      setEngineKind("claude_code");
      setPresetId("");
      setCliPath("");
      setCliArgs([]);
    }
  };

  const isDirty = (init: Partial<CreateAgentConnectionRequest> | undefined): boolean =>
    engineKind !== (init?.engine_kind ?? (initialAuthMode === "local_acp" ? "acp" : "claude_code")) ||
    presetId !== (init?.preset_id ?? "") ||
    cliPath !== (init?.cli_path ?? "") ||
    JSON.stringify(cliArgs) !== JSON.stringify(init?.cli_args ?? []) ||
    displayName !== (init?.display_name ?? "") ||
    model !== (init?.model ?? "");

  const buildRequest = (): CreateAgentConnectionRequest => ({
    auth_mode: authMode,
    billing_mode: "subscription",
    engine_kind: authMode === "local_acp" ? "acp" : engineKind || "claude_code",
    preset_id: presetId || undefined,
    display_name: displayName.trim() || undefined,
    cli_path: authMode === "local_acp" && cliPath.trim() ? cliPath.trim() : undefined,
    cli_args: authMode === "local_acp" ? cliArgs : undefined,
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
    setAuthMode,
    setEngineKind,
    setPresetId,
    setCliPath,
    setCliArgs,
    setDisplayName,
    setModel,
    isDirty,
    buildRequest,
  };
}
