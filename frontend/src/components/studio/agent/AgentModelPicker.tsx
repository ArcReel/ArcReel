import { type MouseEvent, type RefObject, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, Bot, Check, ChevronDown, Gauge, Loader2, Search, Settings, Shield, Star, Terminal, UserCheck } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";

import { ProviderIcon } from "@/components/shared/model-config/ProviderIcon";
import { AgentOptionsSkeleton } from "../shared/StudioSkeleton";
import { Link } from "wouter";
import { settingsSectionPath } from "@/app-routes";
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
import { selectedEffort, DEFAULT_AGENT_REASONING_EFFORTS, type AgentModelOptionsResponse } from "@/types/agent/agent-connection";
import {
  ALL_PERMISSION_MODES,
  type AgentSessionConfig,
  type AgentSessionConfigPatch,
  type PermissionMode,
} from "@/types";
import { ALL_REASONING_EFFORTS, type ReasoningEffort } from "@/types/system/system";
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

/** 模型选择器里的一个可选项：键与服务端收藏同形。 */
interface Candidate {
  key: string;
  source: string;
  sourceLabel: string;
  label: string;
  engineKind: string;
  patch: AgentSessionConfigPatch;
  duplicate?: boolean;
  providerId: string | null;
  model: string | null;
  allowedEfforts?: ReasoningEffort[];
}

interface Source {
  key: string;
  label: string;
  icon: typeof Bot;
  providerId?: string | null;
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
  for (const agent of options.agents) {
    if (agent.health_status !== "ready") continue;
    const source = `agent:${agent.id}`;
    const providerId = agent.provider_id;
    sources.push({ key: source, label: agent.display_name, providerId, icon: agent.source_kind === "local_acp" ? Terminal : UserCheck });
    const group = options.provider_groups.find((g) => g.provider_id === providerId);
    const choices = new Set<string | null>(agent.eligible_models);
    if (!providerId) choices.add(agent.model);
    for (const model of choices) {
      const modelOption = group?.models.find((m) => m.model_id === model);
      candidates.push({
        key: model && agent.eligible_models.length ? `${source}:${model}` : source,
        source,
        sourceLabel: agent.display_name,
        label: modelOption?.display_name || model ||
          `${engineLabel(agent.engine_kind, agent.preset_id, t)} · ${t("dashboard:agent_switch_model_cli_default")}`,
        engineKind: agent.engine_kind,
        patch: { agent_id: agent.id, model },
        providerId,
        model,
        allowedEfforts: !providerId && model
          ? options.direct_model_efforts?.[model]
          : modelOption?.allowed_reasoning_efforts,
      });
    }
  }
  const counts = new Map<string, number>();
  for (const { source, label } of candidates) {
    const key = source + ":" + label;
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  for (const item of candidates) item.duplicate = (counts.get(item.source + ":" + item.label) ?? 0) > 1;
  return { sources, candidates };
}

function favoriteKeys(options: AgentModelOptionsResponse) {
  // 为已有单模型连接添加候选时，将旧收藏指向该连接的默认模型。
  const modelKeys = new Map(options.agents
    .filter(agent => agent.eligible_models.length && (agent.model || agent.provider_id))
    .map(agent => [`agent:${agent.id}`, `agent:${agent.id}:${agent.model ?? agent.eligible_models[0]}`]));
  return [...new Set((options.favorites ?? []).map((key) => modelKeys.get(key) ?? key))];
}

function useAgentModelOptions(pickerOpen: boolean) {
  const [options, setOptions] = useState<AgentModelOptionsResponse>({ agents: [], provider_groups: [] });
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
        setOptions({ ...res, agents: res.agents ?? [], provider_groups: res.provider_groups ?? [] });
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

function resolveEffortOptions(
  sessionConfig: AgentSessionConfig | null,
  candidate: Candidate | null,
  isCurrent: boolean,
): { levels: readonly ReasoningEffort[]; native?: Partial<Record<ReasoningEffort, string>> | null } {
  if (!sessionConfig || sessionConfig.connection_missing) return { levels: [] };
  if (isCurrent) {
    const native = sessionConfig.capabilities?.native_reasoning_efforts;
    if (native) {
      return {
        levels: ALL_REASONING_EFFORTS.filter((level) => native[level]),
        native,
      };
    }
    if (sessionConfig.hide_reasoning_effort) return { levels: [] };
    if (sessionConfig.reasoning_efforts_known) {
      return { levels: sessionConfig.allowed_reasoning_efforts };
    }
    if (candidate?.allowedEfforts) {
      return { levels: candidate.allowedEfforts };
    }
    return {
      levels: sessionConfig.allowed_reasoning_efforts.length
        ? sessionConfig.allowed_reasoning_efforts
        : DEFAULT_AGENT_REASONING_EFFORTS,
    };
  }
  if (candidate?.allowedEfforts) {
    return { levels: candidate.allowedEfforts };
  }
  return { levels: DEFAULT_AGENT_REASONING_EFFORTS };
}

// 从目标行的最后一个落点到强度栏左边缘构成安全三角区。斜穿其他行时，
// 持续向右移动会延长保护，停留 150ms 才切换；垂直移动或键盘聚焦立即切换。
function useModelPreview(open: boolean) {
  const [previewKey, setPreviewKey] = useState<string | null>(null);
  const panel = useRef<HTMLDivElement>(null);
  const origin = useRef<{ x: number; y: number; lastX: number; lastY: number } | null>(null);
  const pending = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const resetPointer = useCallback(() => {
    clearTimeout(pending.current);
    origin.current = null;
  }, []);
  useEffect(() => resetPointer, [open, resetPointer]);

  function focusModel(key: string | null) {
    resetPointer();
    setPreviewKey(key);
  }

  function hoverModel(key: string, { clientX: x, clientY: y }: MouseEvent) {
    const start = origin.current;
    clearTimeout(pending.current);
    function activate() {
      origin.current = { x, y, lastX: x, lastY: y };
      if (key !== previewKey) setPreviewKey(key);
    }
    if (start && key !== previewKey && panel.current &&
        (x > start.lastX || (x === start.lastX && y === start.lastY && x > start.x))) {
      const { left, top, bottom } = panel.current.getBoundingClientRect();
      if (left > x) {
        const progress = (x - start.x) / (left - start.x);
        const offset = y - start.y;
        if (offset >= (top - start.y) * progress - 2 && offset <= (bottom - start.y) * progress + 2) {
          start.lastX = x;
          start.lastY = y;
          pending.current = setTimeout(activate, 150);
          return;
        }
      }
    }
    activate();
  }

  return { previewKey, panel, resetPointer, focusModel, hoverModel };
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
  const { options, favorites, savingFavorites, toggleFavorite, favoriteError, loadState, retry } = useAgentModelOptions(pickerOpen);
  const { sources, candidates } = useMemo(() => buildCatalog(options, t), [options, t]);
  const currentSource = `agent:${sessionConfig?.agent_id}`;
  const selected = sessionConfig?.connection_missing ? null
    : candidates.find((c) => c.source === currentSource && c.model === sessionConfig?.model) ?? null;
  const sourceCandidate = selected ?? candidates.find((c) => c.source === currentSource);
  const [chosenSource, setSource] = useState<string | null>(null);
  const { previewKey, panel, resetPointer, focusModel, hoverModel } = useModelPreview(pickerOpen);
  const source = chosenSource ?? sourceCandidate?.source ?? sources[0]?.key ?? FAVORITES;
  const activeTab = useRef<HTMLButtonElement>(null);
  const activeModel = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!pickerOpen || loadState !== "ready") return;
    activeTab.current?.focus({ preventScroll: true });
    activeTab.current?.scrollIntoView?.({ block: "nearest" });
    activeModel.current?.scrollIntoView?.({ block: "nearest" });
  }, [pickerOpen, loadState, source]);
  const [query, setQuery] = useState("");
  const needle = query.trim().toLocaleLowerCase();
  const listed = needle
    ? candidates.filter((c) => `${c.label} ${c.sourceLabel} ${c.model ?? ""}`.toLocaleLowerCase().includes(needle))
    : source === FAVORITES
      ? favorites.flatMap((key) => candidates.filter((c) => c.key === key))
      : candidates.filter((c) => c.source === source);

  const lockedEngine = hasExistingSession ? sessionConfig?.engine_kind : null;
  const controlsDisabled = disabled || switching;

  const handleOpenChange = (next: boolean) => {
    if (next && (switching || disabled)) return;
    if (next) {
      setQuery("");
      setSource(null);
      focusModel(null);
    }
    onPickerOpenChange(next);
  };
  useEffect(() => {
    if (disabled && pickerOpen) onPickerOpenChange(false);
  }, [disabled, pickerOpen, onPickerOpenChange]);

  const lockReason = (candidate: Candidate) => {
    if (!lockedEngine) return null;
    return candidate.engineKind === lockedEngine ? null : t("dashboard:agent_switch_cross_engine_locked");
  };
  const apply = (patch: AgentSessionConfigPatch) => voidCall(onSwitchConfig(patch));

  const currentEffortMeta = resolveEffortOptions(sessionConfig, selected, true);
  const activeEffort = sessionConfig?.agent_id === null
    ? null
    : selectedEffort(currentEffortMeta.levels, sessionConfig?.reasoning_effort ?? null);
  const effortText = (level: ReasoningEffort, native?: Partial<Record<ReasoningEffort, string>> | null) =>
    native?.[level] ?? t(`dashboard:pm_cap_reasoning_effort_${level}`);

  const previewed = (previewKey ? listed.find((c) => c.key === previewKey && lockReason(c) === null) : null)
    ?? (selected && listed.includes(selected) ? selected : null)
    ?? listed.find((c) => lockReason(c) === null)
    ?? selected
    ?? null;
  const previewIsCurrent = previewed === null || previewed === selected;
  const panelEffortMeta = resolveEffortOptions(sessionConfig, previewed, previewIsCurrent);
  const panelEffortLevels = panelEffortMeta.levels;
  const panelActiveEffort = selectedEffort(panelEffortLevels, sessionConfig?.reasoning_effort ?? null);
  const showEffortColumn = panelEffortLevels.length > 0;

  const triggerLabel = sessionConfig?.connection_missing
    ? t("dashboard:agent_connection_missing_trigger")
    : selected?.label ?? sessionConfig?.model ?? t("dashboard:agent_switch_model_cli_default");
  const triggerEffortLabel = activeEffort ? effortText(activeEffort, currentEffortMeta.native) : null;
  const manageAgents = (
    <Link href={"~" + settingsSectionPath("arcreel-agent")} onClick={() => onPickerOpenChange(false)}
      className="mt-auto flex shrink-0 items-center gap-2 border-t border-border/60 px-3 py-2 text-xs text-muted-foreground transition-colors hover:text-foreground">
      <Settings aria-hidden className="size-3.5 shrink-0" />{t("dashboard:agent_manage")}
    </Link>
  );
  const SelectedIcon = sources.find((s) => s.key === sourceCandidate?.source)?.icon ?? Bot;
  return (
    <Popover open={pickerOpen} onOpenChange={handleOpenChange}>
      <PopoverTrigger
        render={
          <InputGroupButton
            size="xs"
            disabled={controlsDisabled}
            data-testid="agent-model-switcher-trigger"
            aria-label={t("dashboard:agent_switch_model_connection", {
              current: triggerEffortLabel ? `${triggerLabel} · ${triggerEffortLabel}` : triggerLabel,
            })}
            className="min-w-0 max-w-60 shrink justify-start gap-1.5"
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
        {triggerEffortLabel && (
          <span className="-ml-0.5 flex shrink-0 items-center gap-1 text-muted-foreground">
            <span aria-hidden className="text-muted-foreground/60">·</span>
            <span data-testid="agent-trigger-effort" className="text-[11px] font-medium">{triggerEffortLabel}</span>
          </span>
        )}
        <ChevronDown className="size-3 shrink-0 text-muted-foreground" aria-hidden />
      </PopoverTrigger>
      <PopoverContent
        side="top"
        align="start"
        anchor={anchor}
        initialFocus={activeTab}
        sideOffset={6}
        collisionPadding={12}
        collisionAvoidance={{ side: "none", align: "shift" }}
        className={cn(
          "sg-agent-picker overflow-hidden gap-0 rounded-2xl p-0",
          showEffortColumn
            ? "w-[min(34rem,var(--available-width))]"
            : "w-[min(25rem,var(--available-width))]",
        )}
        data-testid="agent-model-picker"
      >
        {loadState === "failed" ? (
          <div role="alert" className="flex items-center gap-2 p-3 text-xs">
            {t("common:load_failed")}
            <Button variant="outline" size="sm" onClick={retry}>{t("common:retry")}</Button>
          </div>
        ) : loadState === "loading" ? (
          <div className="flex p-2"><AgentOptionsSkeleton columns={2} /></div>
        ) : sources.length === 0 && !showEffortColumn ? (
          <><p className="p-3 text-xs text-muted-foreground">{t("dashboard:agent_switch_no_connections")}</p>{manageAgents}</>
        ) : (
          <>
            <div
              className={cn(
                "grid max-h-80 min-h-0 grid-rows-[minmax(0,1fr)] divide-x divide-border/70",
                sources.length === 0
                  ? "grid-cols-[minmax(0,1fr)_8.5rem]"
                  : showEffortColumn
                    ? "grid-cols-[9.25rem_minmax(0,1fr)_7.75rem]"
                    : "grid-cols-[9.5rem_minmax(0,1fr)]",
              )}
            >
              {sources.length > 0 && (
                <div className="flex min-h-0 min-w-0 flex-col">
                  <div role="tablist" aria-orientation="vertical" aria-label={t("dashboard:agent_picker_sources")} className="relative flex flex-col gap-0.5 overflow-y-auto overscroll-contain [scrollbar-width:thin] [scrollbar-color:var(--border)_transparent] p-1.5">
                    {[{ key: FAVORITES, label: t("dashboard:agent_picker_favorites"), icon: Star }, ...sources].map((item) => {
                      const active = !needle && source === item.key;
                      return (
                        <button
                          key={item.key}
                          type="button"
                          role="tab"
                          aria-selected={active}
                          ref={active ? activeTab : undefined}
                          onClick={() => {
                            setQuery("");
                            setSource(item.key);
                            focusModel(null);
                          }}
                          className={cn(
                            "flex min-w-0 items-center gap-2 rounded-lg px-2 py-1.5 text-left text-xs transition-colors duration-150 outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50",
                            active && "bg-primary/12 font-medium text-foreground",
                          )}
                        >
                          {item.providerId
                            ? <ProviderIcon providerId={item.providerId} className="size-4 shrink-0" />
                            : <item.icon aria-hidden className="size-3.5 shrink-0 text-muted-foreground" />}
                          <span className="min-w-0 flex-1 truncate">{item.label}</span>
                        </button>
                      );
                    })}
                  </div>
                  {manageAgents}
                </div>
              )}
              {sources.length === 0 ? (
                <div className="flex min-h-0 min-w-0 flex-col">
                  <p className="p-3 text-xs text-muted-foreground">{t("dashboard:agent_switch_no_connections")}</p>
                  {manageAgents}
                </div>
              ) : (
                <div className="flex min-h-0 min-w-0 flex-col gap-1.5 p-1.5">
                  <InputGroup className="h-8 shrink-0">
                    <InputGroupAddon>
                      <Search aria-hidden />
                    </InputGroupAddon>
                    <InputGroupInput
                      type="search"
                      value={query}
                      onChange={(event) => { focusModel(null); setQuery(event.target.value); }}
                      placeholder={t("dashboard:agent_picker_search")}
                      aria-label={t("dashboard:agent_picker_search")}
                    />
                  </InputGroup>
                  <ul onMouseLeave={resetPointer} aria-label={t("dashboard:agent_picker_models")} className="relative flex min-h-0 flex-col gap-0.5 overflow-y-auto overscroll-contain [scrollbar-width:thin] [scrollbar-color:var(--border)_transparent]">
                    {listed.length === 0 && (
                      <li className="px-2 py-1.5 text-xs text-muted-foreground">
                        {source === FAVORITES && !needle ? t("dashboard:agent_picker_favorites_empty") : t("dashboard:agent_picker_no_match")}
                      </li>
                    )}
                    {listed.map((candidate) => {
                      const reason = lockReason(candidate);
                      const isSelected = candidate === selected;
                      const isPreviewed = showEffortColumn && candidate === previewed;
                      const starred = favorites.includes(candidate.key);
                      return (
                        <li
                          key={candidate.key}
                          data-previewed={isPreviewed || undefined}
                          onMouseEnter={(event) => { if (!reason) hoverModel(candidate.key, event); }}
                          onMouseMove={(event) => { if (!reason) hoverModel(candidate.key, event); }}
                          className={cn(
                            "group/model flex min-w-0 items-center gap-1 rounded-lg border-r-2 border-transparent pr-1",
                            isPreviewed
                              ? "bg-primary/12 font-medium ring-1 ring-inset ring-primary/40 border-primary"
                              : "hover:bg-muted/70",
                          )}
                        >
                          <button
                            type="button"
                            disabled={controlsDisabled || reason !== null}
                            title={reason ?? undefined}
                            aria-current={isSelected ? "true" : undefined}
                            data-testid={`agent-option-${candidate.key}`}
                            ref={isSelected ? activeModel : undefined}
                            onFocus={() => { if (!reason) focusModel(candidate.key); }}
                            onClick={() => {
                              onPickerOpenChange(false);
                              if (!isSelected) apply(candidate.patch);
                            }}
                            className="flex min-w-0 flex-1 flex-col items-start rounded-lg px-2 py-1.5 text-left text-xs outline-none focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-45"
                          >
                            <span className="flex w-full min-w-0 items-center gap-1.5">
                              <span className={cn("min-w-0 flex-1 truncate", isSelected && "font-medium")}>{candidate.label}</span>
                              {isSelected && <Check className="size-3.5 shrink-0 text-primary" aria-hidden />}
                            </span>
                            {candidate.duplicate && (
                              <span className="max-w-full wrap-anywhere text-[11px] text-muted-foreground">{candidate.model}</span>
                            )}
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
              )}
              {showEffortColumn && (
                <div ref={panel} onMouseEnter={resetPointer} className="flex min-h-0 min-w-0 flex-col bg-muted/25 p-1.5" data-testid="agent-effort-panel">
                  <div className="flex items-center gap-1.5 px-2 pt-1 pb-1.5 text-[11px] font-medium text-muted-foreground">
                    <Gauge aria-hidden className="size-3 shrink-0" />
                    <span className="truncate">{t("dashboard:agent_reasoning_effort_label")}</span>
                  </div>
                  <div
                    role="radiogroup"
                    aria-label={t("dashboard:agent_reasoning_effort_label")}
                    className="flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto overscroll-contain [scrollbar-width:thin] [scrollbar-color:var(--border)_transparent]"
                  >
                    {panelEffortLevels.map((level) => {
                      const checked = panelActiveEffort === level;
                      return (
                        <button
                          key={level}
                          type="button"
                          role="radio"
                          aria-checked={checked}
                          disabled={controlsDisabled}
                          onClick={() => {
                            onPickerOpenChange(false);
                            if (previewed && !previewIsCurrent) {
                              apply({ ...previewed.patch, reasoning_effort: level });
                            } else if (level !== (sessionConfig?.reasoning_effort ?? null)) {
                              apply({ reasoning_effort: level });
                            }
                          }}
                          className={cn(
                            "flex w-full items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-left text-xs transition-colors duration-150 outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-45",
                            checked && "bg-primary/12 font-medium text-foreground",
                          )}
                        >
                          <span className="truncate">{effortText(level, panelEffortMeta.native)}</span>
                          {checked && <Check aria-hidden className="size-3.5 shrink-0 text-primary" />}
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}
            </div>
            {hasExistingSession && (
              <p role="note" data-testid="agent-switch-cache-warning" className="shrink-0 border-t border-border/60 px-3 py-2 text-xs text-muted-foreground">
                {t("dashboard:agent_switch_model_cache_warning")}
              </p>
            )}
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
    ? sessionConfig.permission_fallback_reason === "root_prohibits_full_access"
      ? t("dashboard:agent_permission_fallback_root")
      : t("dashboard:agent_permission_fallback")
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
