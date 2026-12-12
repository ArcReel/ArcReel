import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, Check, ChevronDown, Loader2, Shield, Terminal, UserCheck } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";

import { API } from "@/api";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { Button } from "@/components/ui/button";
import { InputGroupButton } from "@/components/ui/input-group";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import type {
  AgentDirectConnectionOption,
  AgentEngineRouteOption,
  AgentModelOption,
  AgentModelOptionsResponse,
  AgentProviderGroup,
  AgentWireProtocol,
} from "@/types/agent/agent-connection";
import {
  ALL_PERMISSION_MODES,
  type AgentModelCapabilitiesResponse,
  type AgentSessionConfig,
  type AgentSessionConfigPatch,
  type PermissionMode,
} from "@/types";
import { ALL_REASONING_EFFORTS, type ReasoningEffort } from "@/types/system/system";
import { reportNonAbortError, voidCall } from "@/utils/async";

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

interface DraftSelection {
  sourceKind: "direct" | "provider";
  connectionId: number | null;
  providerId: string | null;
  model: string | null;
  wireProtocol: AgentWireProtocol | null;
  engineKind: string | null;
}

function engineLabel(engineKind: string, presetId: string | null | undefined, t: (key: string) => string): string {
  if (engineKind === "claude_code") return t("dashboard:agent_engine_name_claude_code");
  if (engineKind === "codex") return t("dashboard:agent_engine_name_codex");
  if (engineKind === "pi") return t("dashboard:agent_engine_name_pi");
  if (engineKind === "acp") {
    return presetId === "antigravity"
      ? t("dashboard:agent_engine_antigravity_option")
      : t("dashboard:agent_engine_acp_local_option");
  }
  return engineKind;
}

function resolveTriggerLabel(
  sessionConfig: AgentSessionConfig | null,
  options: AgentModelOptionsResponse,
  t: (key: string) => string,
): string {
  if (sessionConfig?.connection_missing) return t("dashboard:agent_connection_missing_trigger");

  if (sessionConfig?.source_kind === "provider" && sessionConfig.provider_id) {
    const group = options.provider_groups.find((g) => g.provider_id === sessionConfig.provider_id);
    const modelOpt = group?.models.find((m) => m.model_id === sessionConfig.model);
    if (modelOpt) return modelOpt.display_name || modelOpt.model_id;
    if (sessionConfig.model?.trim()) return sessionConfig.model.trim();
    if (group) return group.provider_name;
    return sessionConfig.provider_id;
  }

  const direct =
    sessionConfig?.connection_id != null
      ? options.direct_connections.find((c) => c.id === sessionConfig.connection_id) ?? null
      : null;
  const model = sessionConfig?.model?.trim() || direct?.model?.trim() || "";
  if (direct && model) return `${direct.display_name} · ${model}`;
  if (direct) return direct.display_name;
  if (model) return model;
  return t("dashboard:agent_switch_model_cli_default");
}

function useAgentModelOptions(pickerOpen: boolean): AgentModelOptionsResponse {
  const [options, setOptions] = useState<AgentModelOptionsResponse>({
    direct_connections: [],
    provider_groups: [],
  });
  const controllerRef = useRef<AbortController | null>(null);

  const load = useCallback(() => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    API.getAgentModelOptions({ signal: controller.signal })
      .then((res) => {
        if (!controller.signal.aborted) {
          setOptions({
            direct_connections: res.direct_connections ?? [],
            provider_groups: res.provider_groups ?? [],
          });
        }
      })
      .catch((err: unknown) => {
        reportNonAbortError("agent-config-bar:list-options", err, controller.signal);
      });
  }, []);

  useEffect(() => {
    load();
    return () => controllerRef.current?.abort();
  }, [load]);

  useEffect(() => {
    if (pickerOpen) load();
  }, [pickerOpen, load]);

  return options;
}

function useCandidateCapabilities(open: boolean, draft: DraftSelection | null) {
  const candidateKey = draft
    ? `${draft.sourceKind}:${draft.connectionId ?? "null"}:${draft.providerId ?? "null"}:${draft.model ?? ""}:${draft.engineKind ?? ""}`
    : "none";
  const [entry, setEntry] = useState<{ key: string; data: AgentModelCapabilitiesResponse | null } | null>(null);

  useEffect(() => {
    if (!open || !draft) return;
    const controller = new AbortController();
    API.getAgentModelCapabilities(
      draft.sourceKind === "provider"
        ? {
            source_kind: "provider",
            provider_id: draft.providerId,
            model: draft.model,
            wire_protocol: draft.wireProtocol,
            engine_kind: draft.engineKind,
          }
        : {
            source_kind: "direct",
            connection_id: draft.connectionId,
            model: draft.model,
          },
      { signal: controller.signal },
    )
      .then((res) => {
        if (!controller.signal.aborted) setEntry({ key: candidateKey, data: res });
      })
      .catch((err: unknown) => {
        reportNonAbortError("agent-config-bar:capabilities", err, controller.signal);
        if (!controller.signal.aborted) setEntry({ key: candidateKey, data: null });
      });
    return () => controller.abort();
  }, [open, draft, candidateKey]);

  return entry?.key === candidateKey ? entry.data : null;
}

function baseDraftFromSession(
  sessionConfig: AgentSessionConfig | null,
  options: AgentModelOptionsResponse,
): DraftSelection | null {
  if (sessionConfig && !sessionConfig.connection_missing) {
    if (sessionConfig.source_kind === "provider" && sessionConfig.provider_id) {
      return {
        sourceKind: "provider",
        connectionId: null,
        providerId: sessionConfig.provider_id,
        model: sessionConfig.model ?? null,
        wireProtocol: sessionConfig.wire_protocol ?? null,
        engineKind: sessionConfig.engine_kind ?? null,
      };
    }
    if (sessionConfig.connection_id != null) {
      return {
        sourceKind: "direct",
        connectionId: sessionConfig.connection_id,
        providerId: null,
        model: sessionConfig.model ?? null,
        wireProtocol: null,
        engineKind: sessionConfig.engine_kind ?? null,
      };
    }
  }

  const firstGroup = options.provider_groups[0];
  if (firstGroup && firstGroup.models.length > 0) {
    const firstModel = firstGroup.models[0];
    return {
      sourceKind: "provider",
      connectionId: null,
      providerId: firstGroup.provider_id,
      model: firstModel.model_id,
      wireProtocol: firstModel.default_wire_protocol,
      engineKind: firstModel.default_engine_kind,
    };
  }
  const activeDirect = options.direct_connections.find((c) => c.is_active) ?? options.direct_connections[0];
  if (activeDirect) {
    return {
      sourceKind: "direct",
      connectionId: activeDirect.id,
      providerId: null,
      model: activeDirect.model ?? null,
      wireProtocol: null,
      engineKind: activeDirect.engine_kind,
    };
  }
  return null;
}

function sameDraft(a: DraftSelection | null, config: AgentSessionConfig | null): boolean {
  if (!a || !config || config.connection_missing) return false;
  const configSourceKind = config.source_kind ?? (config.provider_id ? "provider" : "direct");
  if (a.sourceKind !== configSourceKind) return false;
  if (a.sourceKind === "direct") {
    return a.connectionId === config.connection_id && (a.model ?? null) === (config.model ?? null);
  }
  return (
    a.providerId === (config.provider_id ?? null) &&
    (a.model ?? null) === (config.model ?? null) &&
    (a.engineKind ?? null) === (config.engine_kind ?? null) &&
    (a.wireProtocol ?? null) === (config.wire_protocol ?? null)
  );
}

function findSelectedProviderModel(
  draft: DraftSelection | null,
  groups: AgentProviderGroup[],
): { group: AgentProviderGroup; model: AgentModelOption } | null {
  if (!draft || draft.sourceKind !== "provider" || !draft.providerId || !draft.model) return null;
  const group = groups.find((g) => g.provider_id === draft.providerId);
  const model = group?.models.find((m) => m.model_id === draft.model);
  if (!group || !model) return null;
  return { group, model };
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
  const options = useAgentModelOptions(pickerOpen);
  const [draftOverride, setDraftOverride] = useState<DraftSelection | null>(null);

  const baseDraft = useMemo(() => baseDraftFromSession(sessionConfig, options), [sessionConfig, options]);
  const draft = pickerOpen && draftOverride ? draftOverride : baseDraft;

  useEffect(() => {
    if (disabled && pickerOpen) onPickerOpenChange(false);
  }, [disabled, pickerOpen, onPickerOpenChange]);

  const handleOpenChange = (nextOpen: boolean) => {
    if (switching) return;
    if (nextOpen && disabled) return;
    setDraftOverride(null);
    onPickerOpenChange(nextOpen);
  };

  const controlsDisabled = disabled || switching;
  const lockedEngine =
    hasExistingSession && sessionConfig?.engine_kind !== "legacy_sdk" ? (sessionConfig?.engine_kind ?? null) : null;
  const hasAnyOption = options.direct_connections.length > 0 || options.provider_groups.length > 0;
  const selectedProviderModel = useMemo(
    () => findSelectedProviderModel(draft, options.provider_groups),
    [draft, options.provider_groups],
  );
  const previewCap = useCandidateCapabilities(pickerOpen, draft);

  const hasChanges = Boolean(draft && (!lockedEngine || draft.engineKind === lockedEngine) && (sessionConfig?.connection_missing || !sameDraft(draft, sessionConfig)));
  const currentEffort = sessionConfig?.reasoning_effort ?? null;
  const effortWillReset = Boolean(
    currentEffort &&
      previewCap?.reasoning_efforts_known &&
      !previewCap.allowed_reasoning_efforts.includes(currentEffort),
  );
  const showCacheWarning = Boolean(hasExistingSession && hasChanges);

  const handleSelectDirect = (conn: AgentDirectConnectionOption) => {
    setDraftOverride({
      sourceKind: "direct",
      connectionId: conn.id,
      providerId: null,
      model: conn.model ?? null,
      wireProtocol: null,
      engineKind: conn.engine_kind,
    });
  };

  const handleSelectProviderModel = (group: AgentProviderGroup, model: AgentModelOption) => {
    const lockedRoute = lockedEngine
      ? model.engine_options.find((opt) => opt.engine_kind === lockedEngine)
      : undefined;
    const chosen: AgentEngineRouteOption = lockedRoute ?? {
      engine_kind: model.default_engine_kind,
      wire_protocol: model.default_wire_protocol,
    };
    setDraftOverride({
      sourceKind: "provider",
      connectionId: null,
      providerId: group.provider_id,
      model: model.model_id,
      wireProtocol: chosen.wire_protocol,
      engineKind: chosen.engine_kind,
    });
  };

  const handleEngineOverrideChange = (nextEngine: string | null) => {
    if (!nextEngine || !draft || !selectedProviderModel) return;
    const opt = selectedProviderModel.model.engine_options.find((r) => r.engine_kind === nextEngine);
    if (!opt) return;
    setDraftOverride({
      ...draft,
      engineKind: opt.engine_kind,
      wireProtocol: opt.wire_protocol,
    });
  };

  const handleApply = () => {
    if (controlsDisabled || !draft || !hasChanges) return;
    const patch: AgentSessionConfigPatch =
      draft.sourceKind === "provider"
        ? {
            source_kind: "provider",
            provider_id: draft.providerId,
            model: draft.model,
            wire_protocol: draft.wireProtocol,
            engine_kind: draft.engineKind,
          }
        : {
            source_kind: "direct",
            connection_id: draft.connectionId,
            model: draft.model,
          };
    voidCall(
      onSwitchConfig(patch).then((ok) => {
        if (ok) {
          setDraftOverride(null);
          onPickerOpenChange(false);
        }
      }),
    );
  };

  const triggerLabel = resolveTriggerLabel(sessionConfig, options, t);
  const engineOverrideItems = useMemo(() => {
    if (!selectedProviderModel) return [];
    return selectedProviderModel.model.engine_options.map((opt) => ({
      value: opt.engine_kind,
      label: engineLabel(opt.engine_kind, null, t),
    }));
  }, [selectedProviderModel, t]);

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
              className="min-w-0 max-w-44 shrink justify-start"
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
        <PopoverContent side="top" align="start" className="w-84">
          {!hasAnyOption ? (
            <p className="text-xs text-muted-foreground">{t("dashboard:agent_switch_no_connections")}</p>
          ) : (
            <div className="flex flex-col gap-3">
              <div className="relative flex max-h-72 flex-col gap-3 overflow-y-auto pr-0.5">
                {options.direct_connections.length > 0 && (
                  <div className="flex flex-col gap-1">
                    <span className="px-1 text-xs font-medium text-muted-foreground">
                      {t("dashboard:agent_picker_direct_group")}
                    </span>
                    {options.direct_connections.map((conn) => {
                      const isSelected = draft?.sourceKind === "direct" && draft.connectionId === conn.id;
                      const crossEngineLocked = Boolean(lockedEngine && conn.engine_kind !== lockedEngine);
                      const Icon = conn.auth_mode === "local_acp" ? Terminal : UserCheck;
                      return (
                        <button
                          key={`direct-${conn.id}`}
                          type="button"
                          disabled={controlsDisabled || crossEngineLocked}
                          onClick={() => handleSelectDirect(conn)}
                          data-testid={`agent-option-direct-${conn.id}`}
                          title={crossEngineLocked ? t("dashboard:agent_switch_cross_engine_locked") : undefined}
                          className={cn(
                            "flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-xs transition-colors",
                            isSelected
                              ? "bg-primary/10 text-foreground"
                              : "text-foreground hover:bg-muted/70",
                            crossEngineLocked && "cursor-not-allowed opacity-45",
                          )}
                        >
                          <Icon className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
                          <span className="min-w-0 flex-1 truncate">{conn.display_name}</span>
                          <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 text-xs text-muted-foreground">
                            {engineLabel(conn.engine_kind, conn.preset_id, t)}
                          </span>
                          {isSelected && <Check className="size-3.5 shrink-0 text-primary" aria-hidden />}
                        </button>
                      );
                    })}
                  </div>
                )}

                {options.provider_groups.length > 0 && (
                  <div className="flex flex-col gap-2">
                    <span className="px-1 text-xs font-medium text-muted-foreground">
                      {t("dashboard:agent_picker_api_group")}
                    </span>
                    {options.provider_groups.map((group) => (
                      <div key={group.provider_id} className="flex flex-col gap-0.5">
                        <div className="flex items-center justify-between gap-2 px-1.5 py-0.5">
                          <span className="truncate text-xs font-medium text-subtle-foreground">
                            {group.provider_name}
                          </span>
                          {group.billing_mode === "subscription" && (
                            <span className="shrink-0 rounded bg-muted px-1 py-0.5 text-xs text-muted-foreground">
                              {t("dashboard:usage_subscription_badge")}
                            </span>
                          )}
                        </div>
                        {group.models.map((model) => {
                          const isSelected =
                            draft?.sourceKind === "provider" &&
                            draft.providerId === group.provider_id &&
                            draft.model === model.model_id;
                          const supportsLockedEngine =
                            !lockedEngine ||
                            model.engine_options.some((opt) => opt.engine_kind === lockedEngine);
                          const crossEngineLocked = !supportsLockedEngine;
                          return (
                            <button
                              key={`${group.provider_id}/${model.model_id}`}
                              type="button"
                              disabled={controlsDisabled || crossEngineLocked}
                              onClick={() => handleSelectProviderModel(group, model)}
                              data-testid={`agent-option-model-${group.provider_id}-${model.model_id}`}
                              title={crossEngineLocked ? t("dashboard:agent_switch_cross_engine_locked") : undefined}
                              className={cn(
                                "flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-xs transition-colors",
                                isSelected
                                  ? "bg-primary/10 text-foreground"
                                  : "text-foreground hover:bg-muted/70",
                                crossEngineLocked && "cursor-not-allowed opacity-45",
                              )}
                            >
                              <span className="min-w-0 flex-1 truncate">
                                {model.display_name || model.model_id}
                              </span>
                              {isSelected && <Check className="size-3.5 shrink-0 text-primary" aria-hidden />}
                            </button>
                          );
                        })}
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {selectedProviderModel && selectedProviderModel.model.engine_options.length > 1 && (
                <div className="flex items-center justify-between gap-2 border-t border-border pt-2.5">
                  <label htmlFor="agent-engine-override-select" className="text-xs text-muted-foreground">
                    {t("dashboard:agent_picker_engine_override_label")}
                  </label>
                  <Select
                    items={engineOverrideItems}
                    value={draft?.engineKind ?? selectedProviderModel.model.default_engine_kind}
                    onValueChange={handleEngineOverrideChange}
                    disabled={controlsDisabled || Boolean(lockedEngine)}
                  >
                    <SelectTrigger
                      id="agent-engine-override-select"
                      size="sm"
                      className="w-36"
                      data-testid="agent-engine-override-select"
                    >
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {engineOverrideItems.map((item) => (
                        <SelectItem key={item.value} value={item.value}>
                          {item.label}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              )}

              {showCacheWarning && (
                <div
                  role="note"
                  data-testid="agent-switch-cache-warning"
                  className="flex items-start gap-2 rounded-md border border-warn/40 bg-warn/10 px-2.5 py-2 text-xs text-warn"
                >
                  <AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden />
                  <span className="min-w-0 wrap-break-word">
                    {t("dashboard:agent_switch_model_cache_warning")}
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
                  disabled={controlsDisabled || !hasChanges}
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
  const currentMode: PermissionMode = sessionConfig?.permission_mode ?? "auto";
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

  if (!items.length) return null;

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
        title={sessionConfig?.permission_fallback_reason ? t("dashboard:agent_permission_fallback") : currentLabel}
        data-testid="agent-permission-mode-select"
        className="max-w-28 shrink"
      >
        <Shield className="size-3 shrink-0 text-muted-foreground" aria-hidden />
        <SelectValue className="hidden @min-[24rem]/agent:block" />
      </SelectTrigger>
      <SelectContent side="top" align="start">
        {sessionConfig?.permission_fallback_reason && (
          <p className="max-w-60 px-2 py-1 text-xs text-muted-foreground">{t("dashboard:agent_permission_fallback")}</p>
        )}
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
