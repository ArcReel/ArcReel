import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, ChevronDown, Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";

import { API } from "@/api";
import { ModelIdField } from "@/components/agent/ModelIdField";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { Button } from "@/components/ui/button";
import { InputGroupButton } from "@/components/ui/input-group";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import type { AgentCredential, PresetProvider } from "@/types/agent-credential";
import type {
  AgentModelCapabilitiesResponse,
  AgentSessionConfig,
  AgentSessionConfigPatch,
} from "@/types";
import { ALL_REASONING_EFFORTS, type ReasoningEffort } from "@/types/system";
import { voidCall } from "@/utils/async";

const DEFAULT_EFFORT_SENTINEL = "__default__";

export interface AgentSessionConfigBarProps {
  sessionConfig: AgentSessionConfig | null;
  hasExistingSession: boolean;
  disabled: boolean;
  switching: boolean;
  pickerOpen: boolean;
  onPickerOpenChange: (open: boolean) => void;
  onSwitchConfig: (patch: AgentSessionConfigPatch) => Promise<boolean>;
}

function collectModelOptions(credential: AgentCredential | null, preset: PresetProvider | null): string[] {
  const seen = new Set<string>();
  const add = (value: string | null | undefined) => {
    const trimmed = (value ?? "").trim();
    if (trimmed && !seen.has(trimmed)) seen.add(trimmed);
  };
  if (credential) {
    add(credential.model);
    add(credential.sonnet_model);
    add(credential.opus_model);
    add(credential.haiku_model);
    add(credential.subagent_model);
  }
  if (preset) {
    add(preset.default_model);
    for (const model of preset.suggested_models) add(model);
  }
  return Array.from(seen);
}

function resolveTriggerLabel(
  sessionConfig: AgentSessionConfig | null,
  currentCredential: AgentCredential | null,
  t: (key: string) => string,
): string {
  if (sessionConfig?.credential_missing) return t("agent_credential_missing_trigger");
  const model = sessionConfig?.model?.trim() || currentCredential?.model?.trim() || "";
  if (model) return model;
  if (currentCredential?.display_name) return currentCredential.display_name;
  return t("agent_switch_model_cli_default");
}

function useAgentCredentialsAndPresets(pickerOpen: boolean) {
  const [credentials, setCredentials] = useState<AgentCredential[]>([]);
  const [presets, setPresets] = useState<PresetProvider[]>([]);
  const credControllerRef = useRef<AbortController | null>(null);

  const loadCredentials = useCallback(() => {
    credControllerRef.current?.abort();
    const controller = new AbortController();
    credControllerRef.current = controller;
    API.listAgentCredentials({ signal: controller.signal })
      .then((res) => {
        if (!controller.signal.aborted) setCredentials(res.credentials ?? []);
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    loadCredentials();
    const presetsController = new AbortController();
    API.listAgentPresetProviders({ signal: presetsController.signal })
      .then((res) => {
        if (!presetsController.signal.aborted) setPresets(res.providers ?? []);
      })
      .catch(() => {});
    return () => {
      credControllerRef.current?.abort();
      presetsController.abort();
    };
  }, [loadCredentials]);

  useEffect(() => {
    if (!pickerOpen) return;
    loadCredentials();
  }, [pickerOpen, loadCredentials]);

  return { credentials, presets };
}

function useCandidateCapabilities(open: boolean, credentialId: number | null, model: string) {
  const candidateKey = `${credentialId ?? "null"}:${model.trim()}`;
  const [entry, setEntry] = useState<{ key: string; data: AgentModelCapabilitiesResponse | null } | null>(null);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    API.getAgentModelCapabilities(
      { credential_id: credentialId, model: model.trim() || null },
      { signal: controller.signal },
    )
      .then((res) => {
        if (!controller.signal.aborted) setEntry({ key: candidateKey, data: res });
      })
      .catch(() => {
        if (!controller.signal.aborted) setEntry({ key: candidateKey, data: null });
      });
    return () => controller.abort();
  }, [open, credentialId, model, candidateKey]);

  return entry?.key === candidateKey ? entry.data : null;
}

export function AgentSessionConfigBar({
  sessionConfig,
  hasExistingSession,
  disabled,
  switching,
  pickerOpen,
  onPickerOpenChange,
  onSwitchConfig,
}: AgentSessionConfigBarProps) {
  const { t } = useTranslation(["dashboard", "common"]);
  const { credentials, presets } = useAgentCredentialsAndPresets(pickerOpen);

  const {
    currentCredential, currentEffort, draftCredId, draftModel, draftCredential,
    hasChanges, credChanged, modelOptions, effortWillReset, showCacheWarning,
    handleOpenChange, handleDraftCredentialChange, handleDraftModelChange, handleApply,
  } = useModelPickerDraft({ sessionConfig, hasExistingSession, disabled, switching, pickerOpen,
    onPickerOpenChange, onSwitchConfig }, credentials, presets);

  const controlsDisabled = disabled || switching;

  const credentialSelectItems = useMemo(
    () => credentials.map((c) => ({ value: String(c.id), label: c.display_name })),
    [credentials],
  );

  const triggerLabel = resolveTriggerLabel(sessionConfig, currentCredential, (key) => t(`dashboard:${key}`));

  return (
    <div className="flex min-w-0 flex-1 items-center gap-1.5 text-foreground">
      <Popover open={pickerOpen} onOpenChange={handleOpenChange}>
        <PopoverTrigger
          render={
            <InputGroupButton
              size="xs"
              disabled={controlsDisabled}
              data-testid="agent-model-switcher-trigger"
              aria-label={t("dashboard:agent_switch_model_provider", { current: triggerLabel })}
              className="min-w-0 max-w-44 justify-start"
            />
          }
        >
          {switching ? (
            <Loader2 className="size-3 shrink-0 animate-spin" aria-hidden />
          ) : sessionConfig?.credential_missing ? (
            <AlertTriangle className="size-3 shrink-0 text-warn" aria-hidden />
          ) : null}
          <span className="min-w-0 flex-1">
            <TruncatedText text={triggerLabel} focusable={false} />
          </span>
          <ChevronDown className="size-3 shrink-0 text-muted-foreground" aria-hidden />
        </PopoverTrigger>
        <PopoverContent side="top" align="start" className="w-80">
          {credentials.length === 0 ? (
            <p className="text-xs text-muted-foreground">{t("dashboard:agent_switch_no_credentials")}</p>
          ) : (
            <div className="flex flex-col gap-3">
              <div className="flex flex-col gap-1.5">
                <label htmlFor="agent-session-provider-select" className="text-xs font-medium text-foreground">
                  {t("dashboard:agent_switch_provider_label")}
                </label>
                <Select
                  items={credentialSelectItems}
                  value={draftCredId !== null ? String(draftCredId) : ""}
                  onValueChange={handleDraftCredentialChange}
                  disabled={controlsDisabled}
                >
                  <SelectTrigger
                    id="agent-session-provider-select"
                    size="sm"
                    className="w-full"
                    aria-label={t("dashboard:agent_switch_provider_label")}
                    data-testid="agent-credential-select"
                  >
                    <SelectValue placeholder={t("dashboard:agent_switch_select_provider")} />
                  </SelectTrigger>
                  <SelectContent>
                    {credentialSelectItems.map((item) => (
                      <SelectItem key={item.value} value={item.value}>
                        {item.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>

              <div className="flex flex-col gap-1.5">
                <label htmlFor="agent-session-model-input" className="text-xs font-medium text-foreground">
                  {t("dashboard:agent_switch_model_label")}
                </label>
                <ModelIdField
                  id="agent-session-model-input"
                  value={draftModel}
                  onChange={handleDraftModelChange}
                  options={modelOptions}
                  placeholder={draftCredential?.model || t("dashboard:agent_switch_model_placeholder")}
                  disabled={controlsDisabled}
                />
              </div>

              {showCacheWarning && (
                <div
                  role="note"
                  data-testid="agent-switch-cache-warning"
                  className="flex items-start gap-2 rounded-md border border-warn/40 bg-warn/10 px-2.5 py-2 text-xs text-warn"
                >
                  <AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden />
                  <span className="min-w-0 wrap-break-word">
                    {credChanged
                      ? t("dashboard:agent_switch_credential_cache_warning")
                      : t("dashboard:agent_switch_model_cache_warning")}
                  </span>
                </div>
              )}

              {effortWillReset && currentEffort && (
                <p
                  role="note"
                  data-testid="agent-switch-effort-reset-hint"
                  className="text-xs text-muted-foreground wrap-break-word"
                >
                  {t("dashboard:agent_switch_effort_will_reset_hint", {
                    effort: t(`dashboard:pm_cap_reasoning_effort_${currentEffort}`),
                  })}
                </p>
              )}

              <div className="flex items-center justify-end gap-2">
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  disabled={switching}
                  onClick={() => handleOpenChange(false)}
                >
                  {t("common:cancel")}
                </Button>
                <Button
                  type="button"
                  size="xs"
                  disabled={controlsDisabled || !hasChanges || draftCredId === null}
                  onClick={handleApply}
                  data-testid="agent-model-switcher-apply"
                >
                  {switching && <Loader2 className="animate-spin" aria-hidden />}
                  {t("dashboard:agent_switch_apply")}
                </Button>
              </div>
            </div>
          )}
        </PopoverContent>
      </Popover>

      <ReasoningEffortSelect sessionConfig={sessionConfig} disabled={controlsDisabled} onSwitchConfig={onSwitchConfig} />
    </div>
  );
}

function ReasoningEffortSelect({
  sessionConfig, disabled, onSwitchConfig,
}: Pick<AgentSessionConfigBarProps, "sessionConfig" | "disabled" | "onSwitchConfig">) {
  const { t } = useTranslation("dashboard");
  const currentEffort = sessionConfig?.reasoning_effort ?? null;
  const hideEffort = Boolean(sessionConfig?.hide_reasoning_effort);
  const effortValue = currentEffort ?? DEFAULT_EFFORT_SENTINEL;

  const effortItems = useMemo(() => {
    const allowedEfforts = sessionConfig?.reasoning_efforts_known
      ? sessionConfig.allowed_reasoning_efforts
      : [...ALL_REASONING_EFFORTS];
    const items: { value: string; label: string; menuLabel: string }[] = [
      {
        value: DEFAULT_EFFORT_SENTINEL,
        label: t("dashboard:agent_reasoning_effort_default_short"),
        menuLabel: t("dashboard:agent_reasoning_effort_default"),
      },
    ];
    for (const level of allowedEfforts) {
      const levelLabel = t(`dashboard:pm_cap_reasoning_effort_${level}`);
      items.push({ value: level, label: levelLabel, menuLabel: levelLabel });
    }
    return items;
  }, [sessionConfig, t]);

  const handleEffortChange = (next: string | null) => {
    if (!next || disabled) return;
    const nextEffort: ReasoningEffort | null =
      next === DEFAULT_EFFORT_SENTINEL ? null : (next as ReasoningEffort);
    if (nextEffort === currentEffort) return;
    voidCall(onSwitchConfig({ reasoning_effort: nextEffort }));
  };

  if (hideEffort) return null;
  return (
    <Select
      items={effortItems}
      value={effortValue}
      onValueChange={handleEffortChange}
      disabled={disabled || Boolean(sessionConfig?.credential_missing)}
    >
      <SelectTrigger
        size="sm"
        aria-label={t("dashboard:agent_reasoning_effort_label")}
        data-testid="agent-reasoning-effort-select"
        className="shrink-0"
      >
        <SelectValue />
      </SelectTrigger>
      <SelectContent side="top" align="start">
        {effortItems.map((item) => (
          <SelectItem key={item.value} value={item.value}>
            {item.menuLabel}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function resolveBaseDraft(sessionConfig: AgentSessionConfig | null, credentials: AgentCredential[]) {
  const currentCredId = sessionConfig?.credential_id ?? credentials.find((c) => c.is_active)?.id ?? null;
  const currentCredential = credentials.find((c) => c.id === currentCredId) ?? null;
  const currentModel = sessionConfig?.model ?? currentCredential?.model ?? "";

  const baseCredId = sessionConfig?.credential_missing
    ? (credentials.find((c) => c.is_active)?.id ?? credentials[0]?.id ?? null)
    : currentCredId;
  const baseCredObj = credentials.find((c) => c.id === baseCredId) ?? null;
  const baseModel = sessionConfig?.credential_missing ? (baseCredObj?.model ?? "") : currentModel;

  return { baseCredId, baseModel, currentCredential };
}

function useModelPickerDraft(
  { sessionConfig, hasExistingSession, disabled, switching, pickerOpen, onPickerOpenChange, onSwitchConfig }:
    AgentSessionConfigBarProps,
  credentials: AgentCredential[], presets: PresetProvider[],
) {
  const [draftOverride, setDraftOverride] = useState<{ credId: number | null; model: string } | null>(null);

  const { baseCredId, baseModel, currentCredential } = resolveBaseDraft(sessionConfig, credentials);
  const draftCredId = pickerOpen && draftOverride ? draftOverride.credId : baseCredId;
  const draftModel = pickerOpen && draftOverride ? draftOverride.model : baseModel;

  useEffect(() => {
    if (disabled && pickerOpen) onPickerOpenChange(false);
  }, [disabled, pickerOpen, onPickerOpenChange]);

  const handleOpenChange = (nextOpen: boolean) => {
    if (switching) return;
    if (nextOpen && disabled) return;
    setDraftOverride(null);
    onPickerOpenChange(nextOpen);
  };

  const draftCredential = useMemo(
    () => credentials.find((c) => c.id === draftCredId) ?? null,
    [credentials, draftCredId],
  );
  const draftPreset = useMemo(
    () => (draftCredential ? presets.find((p) => p.id === draftCredential.preset_id) ?? null : null),
    [draftCredential, presets],
  );
  const modelOptions = useMemo(
    () => collectModelOptions(draftCredential, draftPreset),
    [draftCredential, draftPreset],
  );

  const previewCap = useCandidateCapabilities(pickerOpen, draftCredId, draftModel);

  const credChanged = draftCredId !== sessionConfig?.credential_id;
  const normalizedDraftModel = draftModel.trim() || null;
  const normalizedCurrentModel = (sessionConfig?.model ?? "").trim() || null;
  const modelChanged = normalizedDraftModel !== normalizedCurrentModel;
  const hasChanges = Boolean(sessionConfig?.credential_missing) || credChanged || modelChanged;

  const currentEffort = sessionConfig?.reasoning_effort ?? null;
  const effortWillReset = Boolean(
    currentEffort &&
      previewCap?.reasoning_efforts_known &&
      !previewCap.allowed_reasoning_efforts.includes(currentEffort),
  );

  const showCacheWarning = hasExistingSession && (credChanged || modelChanged);

  const handleDraftCredentialChange = (value: string | null) => {
    if (!value) return;
    const nextId = Number(value);
    if (Number.isNaN(nextId)) return;
    const nextCred = credentials.find((c) => c.id === nextId) ?? null;
    setDraftOverride({ credId: nextId, model: nextCred?.model ?? "" });
  };

  const handleDraftModelChange = (nextModel: string) => {
    setDraftOverride({ credId: draftCredId, model: nextModel });
  };

  const handleApply = () => {
    if (disabled || switching || !hasChanges) return;
    const patch: AgentSessionConfigPatch = {};
    if (credChanged || sessionConfig?.credential_missing) {
      patch.credential_id = draftCredId;
      patch.model = normalizedDraftModel;
    } else if (modelChanged) {
      patch.model = normalizedDraftModel;
    }
    voidCall(
      onSwitchConfig(patch).then((ok) => {
        if (ok) {
          setDraftOverride(null);
          onPickerOpenChange(false);
        }
      }),
    );
  };

  return {
    currentCredential, currentEffort, draftCredId, draftModel, draftCredential,
    hasChanges, credChanged, modelOptions, effortWillReset, showCacheWarning,
    handleOpenChange, handleDraftCredentialChange, handleDraftModelChange, handleApply,
  };
}
