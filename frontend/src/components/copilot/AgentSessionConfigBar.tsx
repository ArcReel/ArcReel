import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, ChevronDown, Loader2, Shield } from "lucide-react";
import { useTranslation } from "react-i18next";

import { API } from "@/api";
import { ModelIdField } from "@/components/agent/ModelIdField";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { Button } from "@/components/ui/button";
import { InputGroupButton } from "@/components/ui/input-group";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import type { AgentConnection, PresetProvider } from "@/types/agent-connection";
import {
  ALL_PERMISSION_MODES,
  type AgentModelCapabilitiesResponse,
  type AgentSessionConfig,
  type AgentSessionConfigPatch,
  type PermissionMode,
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

function collectModelOptions(connection: AgentConnection | null, preset: PresetProvider | null): string[] {
  const seen = new Set<string>();
  const add = (value: string | null | undefined) => {
    const trimmed = (value ?? "").trim();
    if (trimmed && !seen.has(trimmed)) seen.add(trimmed);
  };
  if (connection) {
    add(connection.model);
    add(connection.sonnet_model);
    add(connection.opus_model);
    add(connection.haiku_model);
    add(connection.subagent_model);
  }
  if (preset) {
    add(preset.default_model);
    for (const model of preset.suggested_models) add(model);
  }
  return Array.from(seen);
}

function resolveTriggerLabel(
  sessionConfig: AgentSessionConfig | null,
  currentConnection: AgentConnection | null,
  t: (key: string) => string,
): string {
  if (sessionConfig?.connection_missing) return t("agent_connection_missing_trigger");
  const model = sessionConfig?.model?.trim() || currentConnection?.model?.trim() || "";
  if (model) return model;
  if (currentConnection?.display_name) return currentConnection.display_name;
  return t("agent_switch_model_cli_default");
}

function useAgentConnectionsAndPresets(pickerOpen: boolean) {
  const [connections, setConnections] = useState<AgentConnection[]>([]);
  const [presets, setPresets] = useState<PresetProvider[]>([]);
  const connControllerRef = useRef<AbortController | null>(null);

  const loadConnections = useCallback(() => {
    connControllerRef.current?.abort();
    const controller = new AbortController();
    connControllerRef.current = controller;
    API.listAgentConnections({ signal: controller.signal })
      .then((res) => {
        if (!controller.signal.aborted) setConnections(res.connections ?? []);
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    loadConnections();
    const presetsController = new AbortController();
    API.listAgentPresetProviders({ signal: presetsController.signal })
      .then((res) => {
        if (!presetsController.signal.aborted) setPresets(res.providers ?? []);
      })
      .catch(() => {});
    return () => {
      connControllerRef.current?.abort();
      presetsController.abort();
    };
  }, [loadConnections]);

  useEffect(() => {
    if (!pickerOpen) return;
    loadConnections();
  }, [pickerOpen, loadConnections]);

  return { connections, presets };
}

function useCandidateCapabilities(open: boolean, connectionId: number | null, model: string) {
  const candidateKey = `${connectionId ?? "null"}:${model.trim()}`;
  const [entry, setEntry] = useState<{ key: string; data: AgentModelCapabilitiesResponse | null } | null>(null);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    API.getAgentModelCapabilities(
      { connection_id: connectionId, model: model.trim() || null },
      { signal: controller.signal },
    )
      .then((res) => {
        if (!controller.signal.aborted) setEntry({ key: candidateKey, data: res });
      })
      .catch(() => {
        if (!controller.signal.aborted) setEntry({ key: candidateKey, data: null });
      });
    return () => controller.abort();
  }, [open, connectionId, model, candidateKey]);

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
  const { connections, presets } = useAgentConnectionsAndPresets(pickerOpen);

  const {
    currentConnection,
    currentEffort,
    draftConnId,
    draftModel,
    draftConnection,
    hasChanges,
    connChanged,
    modelOptions,
    effortWillReset,
    showCacheWarning,
    handleOpenChange,
    handleDraftConnectionChange,
    handleDraftModelChange,
    handleApply,
  } = useModelPickerDraft(
    {
      sessionConfig,
      hasExistingSession,
      disabled,
      switching,
      pickerOpen,
      onPickerOpenChange,
      onSwitchConfig,
    },
    connections,
    presets,
  );

  const controlsDisabled = disabled || switching;

  const connectionSelectItems = useMemo(
    () =>
      connections.map((c) => ({
        value: String(c.id),
        label: c.display_name,
      })),
    [connections],
  );

  const triggerLabel = resolveTriggerLabel(sessionConfig, currentConnection, (key) => t(`dashboard:${key}`));

  return (
    <div className="flex min-w-0 flex-1 items-center gap-1 overflow-hidden text-foreground">
      <Popover open={pickerOpen} onOpenChange={handleOpenChange}>
        <PopoverTrigger
          render={
            <InputGroupButton
              size="xs"
              disabled={controlsDisabled}
              data-testid="agent-model-switcher-trigger"
              aria-label={t("dashboard:agent_switch_model_connection", { current: triggerLabel })}
              className="min-w-0 max-w-40 shrink justify-start"
            />
          }
        >
          {switching ? (
            <Loader2 className="size-3 shrink-0 animate-spin" aria-hidden />
          ) : sessionConfig?.connection_missing ? (
            <AlertTriangle className="size-3 shrink-0 text-warn" aria-hidden />
          ) : null}
          <span className="min-w-0 flex-1">
            <TruncatedText text={triggerLabel} focusable={false} />
          </span>
          <ChevronDown className="size-3 shrink-0 text-muted-foreground" aria-hidden />
        </PopoverTrigger>
        <PopoverContent side="top" align="start" className="w-80">
          {connections.length === 0 ? (
            <p className="text-xs text-muted-foreground">{t("dashboard:agent_switch_no_connections")}</p>
          ) : (
            <div className="flex flex-col gap-3">
              <div className="flex flex-col gap-1.5">
                <label htmlFor="agent-session-connection-select" className="text-xs font-medium text-foreground">
                  {t("dashboard:agent_switch_connection_label")}
                </label>
                <Select
                  items={connectionSelectItems}
                  value={draftConnId !== null ? String(draftConnId) : ""}
                  onValueChange={handleDraftConnectionChange}
                  disabled={controlsDisabled}
                >
                  <SelectTrigger
                    id="agent-session-connection-select"
                    size="sm"
                    className="w-full"
                    aria-label={t("dashboard:agent_switch_connection_label")}
                    data-testid="agent-connection-select"
                  >
                    <SelectValue placeholder={t("dashboard:agent_switch_select_connection")} />
                  </SelectTrigger>
                  <SelectContent>
                    {connectionSelectItems.map((item) => (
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
                  placeholder={draftConnection?.model || t("dashboard:agent_switch_model_placeholder")}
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
                    {connChanged
                      ? t("dashboard:agent_switch_connection_cache_warning")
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
                  disabled={controlsDisabled || !hasChanges || draftConnId === null}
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
      <PermissionModeSelect sessionConfig={sessionConfig} disabled={controlsDisabled} onSwitchConfig={onSwitchConfig} />
    </div>
  );
}

function PermissionModeSelect({
  sessionConfig,
  disabled,
  onSwitchConfig,
}: Pick<AgentSessionConfigBarProps, "sessionConfig" | "disabled" | "onSwitchConfig">) {
  const { t } = useTranslation("dashboard");
  const currentMode: PermissionMode = sessionConfig?.permission_mode ?? "full-access";
  const caps = sessionConfig?.capabilities;

  const availableModes = useMemo(() => {
    const raw = caps?.supported_permission_modes ?? [...ALL_PERMISSION_MODES];
    return raw.filter((mode) => mode !== "approval-required" || (caps?.enforces_approval_required ?? true));
  }, [caps]);

  const items = useMemo(
    () =>
      availableModes.map((mode) => ({
        value: mode,
        label: t(`dashboard:agent_permission_mode_${mode.replace(/-/g, "_")}`),
      })),
    [availableModes, t],
  );

  if (items.length <= 1) return null;

  const currentLabel = t("dashboard:agent_permission_mode_label", {
    mode: t(`dashboard:agent_permission_mode_${currentMode.replace(/-/g, "_")}`),
  });

  const handleModeChange = (next: string | null) => {
    if (!next || disabled) return;
    if (next === currentMode) return;
    voidCall(onSwitchConfig({ permission_mode: next as PermissionMode }));
  };

  return (
    <Select
      items={items}
      value={currentMode}
      onValueChange={handleModeChange}
      disabled={disabled || Boolean(sessionConfig?.connection_missing)}
    >
      <SelectTrigger
        size="sm"
        aria-label={currentLabel}
        title={currentLabel}
        data-testid="agent-permission-mode-select"
        className="max-w-28 shrink"
      >
        <Shield className="size-3 shrink-0 text-muted-foreground" aria-hidden />
        <SelectValue className="hidden @min-[24rem]/agent:block" />
      </SelectTrigger>
      <SelectContent side="top" align="start">
        {items.map((item) => (
          <SelectItem key={item.value} value={item.value}>
            {item.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function ReasoningEffortSelect({
  sessionConfig,
  disabled,
  onSwitchConfig,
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
      disabled={disabled || Boolean(sessionConfig?.connection_missing)}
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

function resolveBaseDraft(sessionConfig: AgentSessionConfig | null, connections: AgentConnection[]) {
  const currentConnId = sessionConfig?.connection_id ?? connections.find((c) => c.is_active)?.id ?? null;
  const currentConnection = connections.find((c) => c.id === currentConnId) ?? null;
  const currentModel = sessionConfig?.model ?? currentConnection?.model ?? "";

  const baseConnId = sessionConfig?.connection_missing
    ? (connections.find((c) => c.is_active)?.id ?? connections[0]?.id ?? null)
    : currentConnId;
  const baseConnObj = connections.find((c) => c.id === baseConnId) ?? null;
  const baseModel = sessionConfig?.connection_missing ? (baseConnObj?.model ?? "") : currentModel;

  return { baseConnId, baseModel, currentConnection };
}

function useModelPickerDraft(
  {
    sessionConfig,
    hasExistingSession,
    disabled,
    switching,
    pickerOpen,
    onPickerOpenChange,
    onSwitchConfig,
  }: AgentSessionConfigBarProps,
  connections: AgentConnection[],
  presets: PresetProvider[],
) {
  const [draftOverride, setDraftOverride] = useState<{ connId: number | null; model: string } | null>(null);

  const { baseConnId, baseModel, currentConnection } = resolveBaseDraft(sessionConfig, connections);
  const draftConnId = pickerOpen && draftOverride ? draftOverride.connId : baseConnId;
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

  const draftConnection = useMemo(
    () => connections.find((c) => c.id === draftConnId) ?? null,
    [connections, draftConnId],
  );
  const draftPreset = useMemo(
    () => (draftConnection?.preset_id ? presets.find((p) => p.id === draftConnection.preset_id) ?? null : null),
    [draftConnection, presets],
  );
  const modelOptions = useMemo(
    () => collectModelOptions(draftConnection, draftPreset),
    [draftConnection, draftPreset],
  );

  const previewCap = useCandidateCapabilities(pickerOpen, draftConnId, draftModel);

  const connChanged = draftConnId !== sessionConfig?.connection_id;
  const normalizedDraftModel = draftModel.trim() || null;
  const normalizedCurrentModel = (sessionConfig?.model ?? "").trim() || null;
  const modelChanged = normalizedDraftModel !== normalizedCurrentModel;
  const hasChanges = Boolean(sessionConfig?.connection_missing) || connChanged || modelChanged;

  const currentEffort = sessionConfig?.reasoning_effort ?? null;
  const effortWillReset = Boolean(
    currentEffort &&
      previewCap?.reasoning_efforts_known &&
      !previewCap.allowed_reasoning_efforts.includes(currentEffort),
  );

  const showCacheWarning = hasExistingSession && (connChanged || modelChanged);

  const handleDraftConnectionChange = (value: string | null) => {
    if (!value) return;
    const nextId = Number(value);
    if (Number.isNaN(nextId)) return;
    const nextConn = connections.find((c) => c.id === nextId) ?? null;
    setDraftOverride({ connId: nextId, model: nextConn?.model ?? "" });
  };

  const handleDraftModelChange = (nextModel: string) => {
    setDraftOverride({ connId: draftConnId, model: nextModel });
  };

  const handleApply = () => {
    if (disabled || switching || !hasChanges) return;
    const patch: AgentSessionConfigPatch = {};
    if (connChanged || sessionConfig?.connection_missing) {
      patch.connection_id = draftConnId;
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
    currentConnection,
    currentEffort,
    draftConnId,
    draftModel,
    draftConnection,
    hasChanges,
    connChanged,
    modelOptions,
    effortWillReset,
    showCacheWarning,
    handleOpenChange,
    handleDraftConnectionChange,
    handleDraftModelChange,
    handleApply,
  };
}
