import { type RefObject, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, Bot, Check, ChevronDown, Loader2, Search, Shield, Star, Terminal, UserCheck } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";

import { SegmentedControl } from "@/components/ui/segmented-control";
import { ProviderIcon } from "@/components/shared/model-config/ProviderIcon";
import { AgentOptionsSkeleton } from "../shared/StudioSkeleton";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { TruncatedText } from "@/components/shared/TruncatedText";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { InputGroup, InputGroupAddon, InputGroupButton, InputGroupInput } from "@/components/ui/input-group";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import type { AgentModelOptionsResponse, AgentWireProtocol } from "@/types/agent/agent-connection";
import {
  ALL_PERMISSION_MODES,
  type AgentModelCapabilitiesResponse,
  type AgentSessionConfig,
  type AgentSessionConfigPatch,
  type PermissionMode,
} from "@/types";
import type { ReasoningEffort } from "@/types/system/system";
import { reportNonAbortError, voidCall } from "@/utils/async";

export interface AgentModelPickerProps {
  anchor: RefObject<HTMLDivElement | null>;
  sessionConfig: AgentSessionConfig | null;
  hasExistingSession: boolean;
  disabled: boolean;
  switching: boolean;
  pickerOpen: boolean;
  onPickerOpenChange: (open: boolean) => void;
  onSwitchConfig: (patch: AgentSessionConfigPatch) => Promise<boolean>;
}

/** 模型选择器里的一个可选项：直连接入自带模型，供应商模型按引擎路线接入。键与服务端收藏同形。 */
interface Candidate {
  key: string;
  source: string;
  sourceLabel: string;
  label: string;
  engineKind: string;
  patch: AgentSessionConfigPatch;
  engines: { engine_kind: string; wire_protocol: AgentWireProtocol }[];
  providerId: string | null;
  connectionId: number | null;
  model: string | null;
}

interface Source {
  key: string;
  label: string;
  icon: typeof Bot;
}

const FAVORITES = "favorites";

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

function buildCatalog(options: AgentModelOptionsResponse, t: (key: string) => string) {
  const sources: Source[] = [];
  const candidates: Candidate[] = [];
  for (const conn of options.direct_connections) {
    const source = `direct:${conn.id}`;
    sources.push({ key: source, label: conn.display_name, icon: conn.auth_mode === "local_acp" ? Terminal : UserCheck });
    const choices = new Set([conn.model ?? null, ...(conn.models ?? [])]);
    for (const model of choices) {
      candidates.push({
        key: model && conn.models?.length ? `${source}:${model}` : source,
        source,
        sourceLabel: conn.display_name,
        label: model || `${engineLabel(conn.engine_kind, conn.preset_id, t)} · ${t("dashboard:agent_switch_model_cli_default")}`,
        engineKind: conn.engine_kind,
        patch: { source_kind: "direct", connection_id: conn.id, model },
        engines: [],
        providerId: null,
        connectionId: conn.id,
        model,
      });
    }
  }
  for (const group of options.provider_groups) {
    const source = `provider:${group.provider_id}`;
    sources.push({ key: source, label: group.provider_name, icon: Bot });
    for (const model of group.models) {
      candidates.push({
        key: `provider:${group.provider_id}:${model.model_id}`,
        source,
        sourceLabel: group.provider_name,
        label: model.display_name || model.model_id,
        engineKind: model.default_engine_kind,
        patch: {
          source_kind: "provider",
          provider_id: group.provider_id,
          model: model.model_id,
          wire_protocol: model.default_wire_protocol,
          engine_kind: model.default_engine_kind,
        },
        engines: model.engine_options,
        providerId: group.provider_id,
        connectionId: null,
        model: model.model_id,
      });
    }
  }
  return { sources, candidates };
}

function favoriteKeys(options: AgentModelOptionsResponse) {
  // 为已有单模型连接添加候选时，将旧收藏指向该连接的默认模型。
  const legacy = new Map(options.direct_connections
    .filter((conn) => conn.models?.length && conn.model)
    .map((conn) => [`direct:${conn.id}`, `direct:${conn.id}:${conn.model}`]));
  return [...new Set((options.favorites ?? []).map((key) => legacy.get(key) ?? key))];
}

function useAgentModelOptions(pickerOpen: boolean) {
  const [options, setOptions] = useState<AgentModelOptionsResponse>({ direct_connections: [], provider_groups: [] });
  const [favorites, setFavorites] = useState<string[]>([]);
  const [loadState, setLoadState] = useState<"loading" | "ready" | "failed">("loading");
  const [favoriteError, setFavoriteError] = useState<"limit" | "failed" | null>(null);
  const [savingFavorites, setSavingFavorites] = useState(false);
  const controllerRef = useRef<AbortController | null>(null);

  const load = useCallback(() => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    API.getAgentModelOptions({ signal: controller.signal })
      .then((res) => {
        if (controller.signal.aborted) return;
        setOptions({ direct_connections: res.direct_connections ?? [], provider_groups: res.provider_groups ?? [] });
        setFavorites(favoriteKeys(res));
        setLoadState("ready");
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        reportNonAbortError("agent-config-bar:list-options", err);
        setLoadState("failed");
      });
  }, []);

  useEffect(() => {
    load();
    return () => controllerRef.current?.abort();
  }, [load]);
  useEffect(() => {
    if (pickerOpen) load();
  }, [pickerOpen, load]);

  function retry() {
    setLoadState("loading");
    load();
  }

  function toggleFavorite(key: string) {
    const next = favorites.includes(key) ? favorites.filter((item) => item !== key) : [...favorites, key];
    setFavoriteError(null);
    setSavingFavorites(true);
    setFavorites(next);
    API.updateAgentModelFavorites(next)
      .then((res) => {
        controllerRef.current?.abort();
        setFavorites(res.favorites);
        setLoadState("ready");
      })
      .catch((err: unknown) => {
        reportNonAbortError("agent-config-bar:favorites", err);
        setFavorites(favorites);
        setFavoriteError(next.length > 100 ? "limit" : "failed");
      })
      .finally(() => setSavingFavorites(false));
  }

  return { options, favorites, savingFavorites, toggleFavorite, favoriteError, loadState, retry };
}

/** 底栏的推理强度：当前模型用会话配置，其他候选按服务端能力查询；默认档读新会话默认值。 */
function useCandidateEfforts(open: boolean, candidate: Candidate | null, current: AgentSessionConfig | null) {
  const [entry, setEntry] = useState<{ candidate: Candidate; data: AgentModelCapabilitiesResponse | null } | null>(null);
  const [defaultEffort, setDefaultEffort] = useState<ReasoningEffort | null>(null);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    API.getAgentSessionDefaults({ signal: controller.signal })
      .then((res) => !controller.signal.aborted && setDefaultEffort(res.reasoning_effort ?? null))
      .catch((err: unknown) => reportNonAbortError("agent-config-bar:defaults", err, controller.signal));
    return () => controller.abort();
  }, [open]);

  useEffect(() => {
    if (!open || !candidate || current) return;
    const controller = new AbortController();
    API.getAgentModelCapabilities(candidate.patch, { signal: controller.signal })
      .then((data) => !controller.signal.aborted && setEntry({ candidate, data }))
      .catch((err: unknown) => {
        reportNonAbortError("agent-config-bar:capabilities", err, controller.signal);
        if (!controller.signal.aborted) setEntry({ candidate, data: null });
      });
    return () => controller.abort();
  }, [open, candidate, current]);

  const caps = current ?? (entry?.candidate === candidate ? entry.data : null);
  return {
    known: Boolean(caps?.reasoning_efforts_known),
    hidden: Boolean(caps?.hide_reasoning_effort),
    allowed: caps?.reasoning_efforts_known ? caps.allowed_reasoning_efforts : [],
    loading: !current && candidate !== null && entry?.candidate !== candidate,
    defaultEffort,
  };
}

function ModelPicker({
  anchor,
  sessionConfig,
  hasExistingSession,
  disabled,
  switching,
  pickerOpen,
  onPickerOpenChange,
  onSwitchConfig,
}: AgentModelPickerProps) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [panel, setPanel] = useState<HTMLElement | null>(null);
  const measurePanel = useCallback((node: HTMLButtonElement | null) => setPanel(node?.closest("aside") ?? null), []);
  const { options, favorites, savingFavorites, toggleFavorite, favoriteError, loadState, retry } = useAgentModelOptions(pickerOpen);
  const { sources, candidates } = useMemo(() => buildCatalog(options, t), [options, t]);
  const currentSource = sessionConfig?.source_kind === "provider"
    ? `provider:${sessionConfig.provider_id}`
    : `direct:${sessionConfig?.connection_id}`;
  const selected = sessionConfig?.connection_missing ? null
    : candidates.find((c) => c.source === currentSource && c.model === sessionConfig?.model) ?? null;
  const selectedKey = selected?.key ?? null;
  const sourceCandidate = selected ?? candidates.find((c) => c.source === currentSource);
  const [source, setSource] = useState<string>(FAVORITES);
  const [query, setQuery] = useState("");
  const [highlightKey, setHighlightKey] = useState<string | null>(null);
  const needle = query.trim().toLocaleLowerCase();
  const listed = needle
    ? candidates.filter((c) => `${c.label} ${c.sourceLabel} ${c.model ?? ""}`.toLocaleLowerCase().includes(needle))
    : source === FAVORITES
      ? favorites.flatMap((key) => candidates.filter((c) => c.key === key))
      : candidates.filter((c) => c.source === source);

  const highlight = listed.find(c => c.key === highlightKey) ?? listed[0] ?? null;
  const highlightIsCurrent = highlight !== null && highlight === selected;
  const efforts = useCandidateEfforts(pickerOpen, highlight, highlightIsCurrent ? sessionConfig : null);
  const lockedEngine = hasExistingSession ? sessionConfig?.engine_kind : null;
  const controlsDisabled = disabled || switching;

  const handleOpenChange = (next: boolean) => {
    if (next && (switching || disabled)) return;
    if (next) {
      setQuery("");
      setHighlightKey(selectedKey);
      setSource(favorites.length > 0 ? FAVORITES : (sourceCandidate?.source ?? sources[0]?.key ?? FAVORITES));
    }
    onPickerOpenChange(next);
  };
  useEffect(() => {
    if (disabled && pickerOpen) onPickerOpenChange(false);
  }, [disabled, pickerOpen, onPickerOpenChange]);

  const lockReason = (candidate: Candidate) => {
    if (!lockedEngine) return null;
    const supported = candidate.engines.length > 0
      ? candidate.engines.some((route) => route.engine_kind === lockedEngine)
      : candidate.engineKind === lockedEngine;
    return supported ? null : t("dashboard:agent_switch_cross_engine_locked");
  };
  const lockedPatch = (candidate: Candidate): AgentSessionConfigPatch => {
    const route = lockedEngine ? candidate.engines.find((r) => r.engine_kind === lockedEngine) : undefined;
    return route ? { ...candidate.patch, engine_kind: route.engine_kind, wire_protocol: route.wire_protocol } : candidate.patch;
  };
  const apply = (patch: AgentSessionConfigPatch) => voidCall(onSwitchConfig(patch));

  const effortLabel = (effort: ReasoningEffort | null) =>
    effort ? t(`dashboard:pm_cap_reasoning_effort_${effort}`) : t("dashboard:agent_reasoning_effort_engine");
  const triggerLabel = sessionConfig?.connection_missing
    ? t("dashboard:agent_connection_missing_trigger")
    : [selected?.label ?? sessionConfig?.model ?? t("dashboard:agent_switch_model_cli_default"),
       sessionConfig?.reasoning_effort ? effortLabel(sessionConfig.reasoning_effort) : null]
        .filter(Boolean)
        .join(" · ");
  const SelectedIcon = sources.find((s) => s.key === sourceCandidate?.source)?.icon ?? Bot;
  const effortRows: (ReasoningEffort | null)[] = [null, ...efforts.allowed];
  const defaultRow = efforts.defaultEffort && efforts.allowed.includes(efforts.defaultEffort) ? efforts.defaultEffort : null;
  const currentEffort = highlightIsCurrent ? (sessionConfig?.reasoning_effort ?? null) : undefined;

  return (
    <Popover open={pickerOpen} onOpenChange={handleOpenChange}>
      <PopoverTrigger
        render={
          <InputGroupButton
            size="xs"
            disabled={controlsDisabled}
            ref={measurePanel}
            data-testid="agent-model-switcher-trigger"
            aria-label={t("dashboard:agent_switch_model_connection", { current: triggerLabel })}
            className="min-w-0 max-w-48 shrink justify-start"
          />
        }
      >
        {switching ? (
          <Loader2 className="size-3 shrink-0 animate-spin" aria-hidden />
        ) : sessionConfig?.connection_missing ? (
          <AlertTriangle className="size-3 shrink-0 text-warn" aria-hidden />
        ) : (
          sourceCandidate?.providerId ? <ProviderIcon providerId={sourceCandidate.providerId} className="size-4 shrink-0" />
            : <SelectedIcon className="size-3 shrink-0 text-muted-foreground" aria-hidden />
        )}
        <span className="min-w-0 flex-1">
          <TruncatedText text={triggerLabel} focusable={false} />
        </span>
        <ChevronDown className="size-3 shrink-0 text-muted-foreground" aria-hidden />
      </PopoverTrigger>
      <PopoverContent
        side="top"
        anchor={anchor}
        sideOffset={6}
        collisionBoundary={panel ?? undefined}
        collisionPadding={12}
        collisionAvoidance={{ side: "none", align: "shift" }}
        className="sg-agent-picker w-[min(var(--anchor-width),var(--available-width),36rem)] gap-0 rounded-2xl p-0"
        data-testid="agent-model-picker"
      >
        {loadState === "failed" ? (
          <div role="alert" className="flex items-center gap-2 p-3 text-xs">
            {t("common:load_failed")}
            <Button variant="outline" size="sm" onClick={retry}>{t("common:retry")}</Button>
          </div>
        ) : loadState === "loading" ? (
          <div className="flex p-2"><AgentOptionsSkeleton columns={2} /></div>
        ) : sources.length === 0 ? (
          <p className="p-3 text-xs text-muted-foreground">{t("dashboard:agent_switch_no_connections")}</p>
        ) : (
          <>
            <div className="grid max-h-80 min-h-0 grid-cols-[34%_minmax(0,1fr)] grid-rows-[minmax(0,1fr)] divide-x divide-border">
              <div role="tablist" aria-orientation="vertical" aria-label={t("dashboard:agent_picker_sources")} className="relative flex flex-col gap-0.5 overflow-y-auto p-1.5">
                {[{ key: FAVORITES, label: t("dashboard:agent_picker_favorites"), icon: Star }, ...sources].map((item) => {
                  const active = !needle && source === item.key;
                  return (
                    <button
                      key={item.key}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      onClick={() => {
                        setQuery("");
                        setHighlightKey(null);
                        setSource(item.key);
                      }}
                      className={cn(
                        "flex min-w-0 items-center gap-2 rounded-md px-2 py-1.5 text-left text-xs outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50",
                        active && "bg-primary/12 text-foreground",
                      )}
                    >
                      {item.key.startsWith("provider:")
                        ? <ProviderIcon providerId={item.key.slice(9)} className="size-4 shrink-0" />
                        : <item.icon aria-hidden className="size-3.5 shrink-0 text-muted-foreground" />}
                      <span className="min-w-0 flex-1 truncate">{item.label}</span>
                    </button>
                  );
                })}
              </div>
              <div className="flex min-h-0 min-w-0 flex-col gap-1.5 p-1.5">
                <InputGroup className="h-8 shrink-0">
                  <InputGroupAddon>
                    <Search aria-hidden />
                  </InputGroupAddon>
                  <InputGroupInput
                    type="search"
                    value={query}
                    onChange={(event) => setQuery(event.target.value)}
                    placeholder={t("dashboard:agent_picker_search")}
                    aria-label={t("dashboard:agent_picker_search")}
                  />
                </InputGroup>
                <ul aria-label={t("dashboard:agent_picker_models")} className="relative flex min-h-0 flex-col gap-0.5 overflow-y-auto">
                  {listed.length === 0 && (
                    <li className="px-2 py-1.5 text-xs text-muted-foreground">
                      {source === FAVORITES && !needle ? t("dashboard:agent_picker_favorites_empty") : t("dashboard:agent_picker_no_match")}
                    </li>
                  )}
                  {listed.map((candidate) => {
                    const reason = lockReason(candidate);
                    const isSelected = candidate === selected;
                    const starred = favorites.includes(candidate.key);
                    return (
                      <li
                        key={candidate.key}
                        className={cn(
                          "group/model flex min-w-0 items-center gap-1 rounded-md pr-1 hover:bg-muted/70",
                          candidate.key === highlight?.key && "bg-muted",
                        )}
                      >
                        <button
                          type="button"
                          disabled={controlsDisabled || reason !== null}
                          title={reason ?? undefined}
                          aria-current={isSelected ? "true" : undefined}
                          data-testid={`agent-option-${candidate.key}`}
                          onFocus={() => setHighlightKey(candidate.key)}
                          onClick={() => {
                            setHighlightKey(candidate.key);
                            if (!isSelected) apply(lockedPatch(candidate));
                          }}
                          className="flex min-w-0 flex-1 flex-col items-start rounded-md px-2 py-1 text-left text-xs outline-none focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-45"
                        >
                          <span className="flex w-full min-w-0 items-center gap-1.5">
                            <span className="min-w-0 flex-1 truncate">{candidate.label}</span>
                            {isSelected && <Check className="size-3.5 shrink-0 text-primary" aria-hidden />}
                          </span>
                          {(needle || source === FAVORITES) && (
                            <span className="max-w-full truncate text-muted-foreground">{candidate.sourceLabel}</span>
                          )}
                          {reason && <span className="max-w-full truncate text-muted-foreground">{reason}</span>}
                        </button>
                        <button
                          type="button"
                          aria-pressed={starred}
                          disabled={savingFavorites}
                          aria-label={t(starred ? "dashboard:agent_picker_unfavorite" : "dashboard:agent_picker_favorite", { name: candidate.label })}
                          onClick={() => toggleFavorite(candidate.key)}
                          className={cn(
                            "grid size-6 shrink-0 place-items-center rounded-md outline-none hover:bg-background focus-visible:ring-3 focus-visible:ring-ring/50",
                            !starred && "opacity-0 group-hover/model:opacity-100 focus-visible:opacity-100",
                          )}
                        >
                          <Star aria-hidden className={cn("size-3.5", starred ? "fill-current text-primary" : "text-muted-foreground")} />
                        </button>
                      </li>
                    );
                  })}
                </ul>
                {favoriteError && (
                  <p role="alert" className="shrink-0 px-1 text-xs text-destructive">
                    {t(favoriteError === "limit" ? "dashboard:agent_picker_favorites_limit" : "dashboard:agent_picker_favorites_failed")}
                  </p>
                )}
              </div>
            </div>
            <div className="flex shrink-0 flex-col gap-1.5 border-t p-2">
              {hasExistingSession && (
                <p role="note" data-testid="agent-switch-cache-warning" className="text-xs text-muted-foreground">
                  {t("dashboard:agent_switch_model_cache_warning")}
                </p>
              )}
              {highlight && highlight.engines.length > 1 && highlightIsCurrent && !lockedEngine && (
                <SegmentedControl
                  className="min-w-0 [&_button]:min-w-0 [&_button]:flex-1 [&_button]:px-1 [&_.sg-seg-label]:truncate"
                  label={t("agent_switch_connection_label")}
                  options={highlight.engines.map(route => ({
                    value: route.engine_kind, label: engineLabel(route.engine_kind, null, t), disabled: controlsDisabled,
                  }))}
                  value={sessionConfig?.engine_kind ?? highlight.engineKind}
                  onChange={kind => {
                    const route = highlight.engines.find(item => item.engine_kind === kind);
                    if (route) apply({ ...highlight.patch, engine_kind: kind, wire_protocol: route.wire_protocol });
                  }}
                />
              )}
              {highlight && !efforts.hidden && (
                <>
                  <div className="flex items-center justify-between gap-1 text-xs text-muted-foreground">
                    {t("dashboard:agent_reasoning_effort_label")}
                    {efforts.loading ? <Loader2 aria-hidden className="size-3 animate-spin" /> : (
                      <span>{t("dashboard:agent_reasoning_effort_default_short")} · {effortLabel(defaultRow)}</span>
                    )}
                  </div>
                  <SegmentedControl
                    label={t("dashboard:agent_reasoning_effort_label")}
                    className="min-w-0 [&_button]:h-7 [&_button]:min-w-0 [&_button]:grow [&_button]:px-1 [&_button]:text-xs [&_.sg-seg-label]:truncate"
                    value={currentEffort === undefined ? "" : currentEffort ?? "engine"}
                    options={effortRows.map(effort => ({
                      value: effort ?? "engine",
                      label: effortLabel(effort),
                      title: effortLabel(effort),
                      disabled: controlsDisabled || efforts.loading || !!lockReason(highlight),
                    }))}
                    onChange={value => {
                      const reasoning_effort = efforts.allowed.find(effort => effort === value) ?? null;
                      apply(highlightIsCurrent ? { reasoning_effort } : { ...lockedPatch(highlight), reasoning_effort });
                    }}
                  />
                  {!efforts.known && !efforts.loading && (
                    <p className="text-xs text-muted-foreground">{t("dashboard:agent_reasoning_effort_unknown")}</p>
                  )}
                </>
              )}
            </div>
          </>
        )}
      </PopoverContent>
    </Popover>
  );
}

/** 权限芯片只写实际生效的档位；切换菜单说明每档含义，并给出引擎不支持时的回退原因。 */
function PermissionChip({
  sessionConfig,
  disabled,
  onSwitchConfig,
}: Pick<AgentModelPickerProps, "sessionConfig" | "disabled" | "onSwitchConfig">) {
  const { t } = useTranslation("dashboard");
  const [open, setOpen] = useState(false);
  if (disabled && open) setOpen(false);
  const currentMode: PermissionMode = sessionConfig?.permission_mode ?? "auto";
  const caps = sessionConfig?.capabilities;
  const supported = (mode: PermissionMode) =>
    (caps?.supported_permission_modes ?? ALL_PERMISSION_MODES).includes(mode) &&
    (mode !== "approval-required" || (caps?.enforces_approval_required ?? true));
  const modeName = (mode: PermissionMode) => t(`dashboard:agent_permission_mode_${mode.replace(/-/g, "_")}`);
  const label = t("dashboard:agent_permission_mode_label", { mode: modeName(currentMode) });
  // 「每次审批」在不能拦截的引擎上按安全策略拒绝启动（不降级），发送前就在这里说明。
  const blocked = Boolean(caps) && !supported(currentMode);
  const note = sessionConfig?.permission_fallback_reason
    ? t("dashboard:agent_permission_fallback")
    : blocked
      ? t("dashboard:agent_permission_current_unsupported", { mode: modeName(currentMode) })
      : null;

  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <DropdownMenuTrigger
        render={
          <InputGroupButton
            size="xs"
            disabled={disabled || Boolean(sessionConfig?.connection_missing)}
            aria-label={label}
            title={label}
            data-testid="agent-permission-chip"
            className="max-w-32 shrink"
          />
        }
      >
        <Shield className={cn("size-3 shrink-0", note ? "text-warn" : "text-muted-foreground")} aria-hidden />
        <span className="min-w-0 truncate @max-[22rem]/agent:sr-only">{modeName(currentMode)}</span>
      </DropdownMenuTrigger>
      <DropdownMenuContent side="top" align="end" className="w-72" data-testid="agent-permission-menu">
        {note && (
          <p role="note" className="px-2 pt-1.5 pb-1 text-xs text-warn">
            {note}
          </p>
        )}
        <DropdownMenuGroup label={t("dashboard:agent_permission_title")}>
          <DropdownMenuRadioGroup
            value={currentMode}
            onValueChange={(next: string) => {
              if (next !== currentMode) voidCall(onSwitchConfig({ permission_mode: next as PermissionMode }));
            }}
          >
            {ALL_PERMISSION_MODES.filter(supported).map((mode) => (
              <DropdownMenuRadioItem key={mode} value={mode} closeOnClick className="items-start">
                <span className="flex min-w-0 flex-col gap-0.5">
                  <span>{modeName(mode)}</span>
                  <span className="text-xs text-muted-foreground">
                    {t(`dashboard:agent_permission_desc_${mode.replace(/-/g, "_")}`)}
                  </span>
                </span>
              </DropdownMenuRadioItem>
            ))}
          </DropdownMenuRadioGroup>
        </DropdownMenuGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export default function AgentModelPicker(props: AgentModelPickerProps) {
  return (
    <div className="flex min-w-0 flex-1 items-center gap-1 overflow-hidden text-foreground">
      <ModelPicker {...props} />
      <PermissionChip
        sessionConfig={props.sessionConfig}
        disabled={props.disabled || props.switching}
        onSwitchConfig={props.onSwitchConfig}
      />
    </div>
  );
}
