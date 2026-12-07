import { useState } from "react";

import type {
  AgentAuthMode,
  AgentBillingMode,
  AgentWireProtocol,
  CreateAgentConnectionRequest,
  PresetProvider,
} from "@/types/agent-connection";
import { parseMultiplier } from "@/utils/multiplier";

export interface CredentialForm {
  authMode: AgentAuthMode;
  billingMode: AgentBillingMode;
  protocol: AgentWireProtocol;
  engineKind: string;
  presetId: string;
  cliPath: string;
  cliArgs: string[];
  apiKey: string;
  baseUrl: string;
  displayName: string;
  model: string;
  haikuModel: string;
  sonnetModel: string;
  opusModel: string;
  subagentModel: string;
  multiplierText: string;
  multiplierInvalid: boolean;
  setAuthMode: (v: AgentAuthMode) => void;
  setBillingMode: (v: AgentBillingMode) => void;
  setProtocol: (v: AgentWireProtocol) => void;
  setEngineKind: (v: string) => void;
  setCliPath: (v: string) => void;
  setCliArgs: (v: string[]) => void;
  setSubscriptionPresetId: (v: string) => void;
  setApiKey: (v: string) => void;
  setBaseUrl: (v: string) => void;
  setDisplayName: (v: string) => void;
  setModel: (v: string) => void;
  setHaikuModel: (v: string) => void;
  setSonnetModel: (v: string) => void;
  setOpusModel: (v: string) => void;
  setSubagentModel: (v: string) => void;
  setMultiplierText: (v: string) => void;
  setPreset: (id: string) => void;
  isDirty: (initial: Partial<CreateAgentConnectionRequest> | undefined) => boolean;
  buildRequest: () => CreateAgentConnectionRequest;
}

export function useCredentialForm(
  initial: Partial<CreateAgentConnectionRequest> | undefined,
  customSentinelId: string,
  presets: PresetProvider[],
): CredentialForm {
  const initialAuthMode: AgentAuthMode = initial?.auth_mode ?? "api_key";
  const initialBillingMode: AgentBillingMode =
    initial?.billing_mode ?? (initialAuthMode === "subscription" ? "subscription" : "metered");
  const [authMode, setAuthModeState] = useState<AgentAuthMode>(initialAuthMode);
  const [billingMode, setBillingMode] = useState<AgentBillingMode>(initialBillingMode);
  const [protocol, setProtocolState] = useState<AgentWireProtocol>(initial?.protocol ?? "anthropic");
  const [engineKind, setEngineKind] = useState<string>(initial?.engine_kind ?? "");
  const [apiKeyPresetId, setApiKeyPresetId] = useState(
    initialAuthMode === "api_key" ? initial?.preset_id ?? customSentinelId : customSentinelId,
  );
  const [subscriptionPresetId, setSubscriptionPresetId] = useState(
    initialAuthMode === "subscription" ? initial?.preset_id ?? customSentinelId : customSentinelId,
  );
  const presetId = authMode === "api_key" ? apiKeyPresetId : subscriptionPresetId;
  const [cliPath, setCliPath] = useState(initial?.cli_path ?? "");
  const [cliArgs, setCliArgs] = useState<string[]>(initial?.cli_args ? [...initial.cli_args] : []);
  const [apiKey, setApiKey] = useState(initial?.api_key ?? "");
  const [baseUrl, setBaseUrl] = useState(initial?.base_url ?? "");
  const [displayName, setDisplayName] = useState(initial?.display_name ?? "");
  const [model, setModel] = useState(initial?.model ?? "");
  const [haikuModel, setHaikuModel] = useState(initial?.haiku_model ?? "");
  const [sonnetModel, setSonnetModel] = useState(initial?.sonnet_model ?? "");
  const [opusModel, setOpusModel] = useState(initial?.opus_model ?? "");
  const [subagentModel, setSubagentModel] = useState(initial?.subagent_model ?? "");
  const [multiplierText, setMultiplierText] = useState(String(initial?.multiplier ?? 1));
  const multiplier = parseMultiplier(multiplierText);

  const clearModels = () => {
    setModel("");
    setHaikuModel("");
    setSonnetModel("");
    setOpusModel("");
    setSubagentModel("");
  };

  const setAuthMode = (next: AgentAuthMode) => {
    if (next === authMode) return;
    clearModels();
    setAuthModeState(next);
    setBillingMode(next === "subscription" ? "subscription" : "metered");
    setEngineKind(next === "subscription" ? "claude_code" : "");
  };

  const setProtocol = (next: AgentWireProtocol) => {
    if (next === protocol) return;
    setProtocolState(next);
    setEngineKind("");
    clearModels();
    if (next !== "anthropic") {
      setApiKeyPresetId(customSentinelId);
    }
  };

  const setPreset = (id: string) => {
    if (id === presetId) return;
    setApiKeyPresetId(id);
    clearModels();
    if (id === customSentinelId) {
      setBaseUrl("");
      setDisplayName("");
    } else {
      const next = presets.find((p) => p.id === id);
      setBaseUrl(next?.messages_url ?? "");
      setDisplayName(next?.display_name ?? "");
    }
  };

  const isDirty = (init: Partial<CreateAgentConnectionRequest> | undefined): boolean =>
    apiKey.trim() !== "" ||
    billingMode !== (init?.billing_mode ?? (initialAuthMode === "subscription" ? "subscription" : "metered")) ||
    engineKind !== (init?.engine_kind ?? "") ||
    cliPath !== (init?.cli_path ?? "") ||
    JSON.stringify(cliArgs) !== JSON.stringify(init?.cli_args ?? []) ||
    displayName !== (init?.display_name ?? "") ||
    baseUrl !== (init?.base_url ?? "") ||
    model !== (init?.model ?? "") ||
    haikuModel !== (init?.haiku_model ?? "") ||
    sonnetModel !== (init?.sonnet_model ?? "") ||
    opusModel !== (init?.opus_model ?? "") ||
    subagentModel !== (init?.subagent_model ?? "") ||
    multiplier !== (init?.multiplier ?? 1);

  const buildRequest = (): CreateAgentConnectionRequest => ({
    auth_mode: authMode,
    billing_mode: billingMode,
    protocol: authMode === "api_key" ? protocol : undefined,
    engine_kind: engineKind || undefined,
    preset_id:
      authMode === "api_key" && protocol === "anthropic"
        ? presetId
        : authMode === "subscription" && engineKind === "acp"
          ? presetId || undefined
          : undefined,
    api_key: authMode === "api_key" ? apiKey : undefined,
    display_name: displayName || undefined,
    base_url: authMode === "api_key" ? (baseUrl || undefined) : undefined,
    cli_path: authMode === "subscription" && cliPath.trim() ? cliPath.trim() : undefined,
    cli_args: authMode === "subscription" && engineKind === "acp" ? cliArgs : undefined,
    model: model || undefined,
    haiku_model: haikuModel || undefined,
    sonnet_model: sonnetModel || undefined,
    opus_model: opusModel || undefined,
    subagent_model: subagentModel || undefined,
    multiplier,
  });

  return {
    authMode,
    billingMode,
    protocol,
    engineKind,
    presetId,
    cliPath,
    cliArgs,
    apiKey,
    baseUrl,
    displayName,
    model,
    haikuModel,
    sonnetModel,
    opusModel,
    subagentModel,
    multiplierText,
    multiplierInvalid: multiplier === undefined,
    setAuthMode,
    setBillingMode,
    setProtocol,
    setEngineKind,
    setCliPath,
    setCliArgs,
    setSubscriptionPresetId,
    setApiKey,
    setBaseUrl,
    setDisplayName,
    setModel,
    setHaikuModel,
    setSonnetModel,
    setOpusModel,
    setSubagentModel,
    setMultiplierText,
    setPreset,
    isDirty,
    buildRequest,
  };
}
