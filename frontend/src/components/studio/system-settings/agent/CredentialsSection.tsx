import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { Bot, CheckCircle2, CircleAlert, Ellipsis, KeyRound, Pencil, Play, Plus, Star, Terminal, Trash2, UserCheck, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { AgentActivitySkeleton, AgentSettingsSkeleton } from "@/components/studio/shared/StudioSkeleton";
import { DialogBody, DialogFooter } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { AgentIcon, agentHarness, harnesses, oauthEngines } from "@/components/studio/agent/AgentIcon";
import { AgentModelSelector } from "@/components/studio/agent/AgentModelSelector";
import { BrandOrb } from "@/components/ui/orb";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Link } from "wouter";

import { API } from "@/api";
import { providerSettingsPath, settingsSectionPath } from "@/app-routes";
import { ConfigIssueNotice } from "@/components/studio/system-settings/ConfigIssueNotice";
import { useConfirmLeave, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button, buttonVariants } from "@/components/ui/button";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { useHarnessStatusStore, useInUseHarnessUpdates } from "@/stores/harness-status-store";
import { useConfigStatusStore, useSectionConfigIssues } from "@/stores/config-status-store";
import { ALL_PERMISSION_MODES, type CliEngineStatus, type AgentSessionConfigPatch, type AgentSessionDefaultsResponse } from "@/types";
import type {
  AcpRegistryEntry, Agent, AgentModelOptionsResponse, AgentProviderGroup, AgentWireProtocol, CreateAgentRequest, AgentTestResult,
} from "@/types/agent/agent-connection";
import { errMsg, voidCall } from "@/utils/async";
import { createProviderLabel } from "@/utils/providers/provider-models";

import { ACP_CUSTOM_PRESET_ID, AcpPresetPicker } from "./AcpLocalCommandEditor";
import { isHarnessJobRunning, useHarnessJob } from "./useHarnessJob";
import { AddCredentialModal, HarnessInstall } from "./AddCredentialModal";
import { AgentChoice } from "./AgentChoice";

interface Sources {
  options: AgentModelOptionsResponse;
  defaults: AgentSessionDefaultsResponse;
}

type Source = "provider" | "oauth" | "local_acp";
const sourceGrid = "grid grid-cols-1 gap-3 @xl/page:grid-cols-3";

export function CredentialsSection() {
  const { t } = useTranslation("dashboard");
  const issues = useSectionConfigIssues("arcreel-agent");
  const [data, setData] = useState<Sources | null>(null);
  const [open, setOpen] = useState(false);
  const [editor, setEditor] = useState<Source | Agent | null>(null);
  const statuses = useHarnessStatusStore(s => s.initialized ? s.engines : null);
  const inUseUpdates = useInUseHarnessUpdates();
  const loadStatus = useHarnessStatusStore(s => s.loadStatus);
  const [dialog, setDialog] = useState<{ edit?: Agent; preset?: AcpRegistryEntry; initial: CreateAgentRequest } | null>(null);
  const [remove, setRemove] = useState<Agent | null>(null);
  const [busy, setBusy] = useState(false);
  const [permissionSave, setPermissionSave] = useState<Promise<boolean> | null>(null);
  const [error, setError] = useState("");
  const confirmLeave = useConfirmLeave();
  const request = useRef<AbortController | null>(null);
  const favoritesVersion = useRef(0);
  const load = useCallback(async (updated?: AgentSessionDefaultsResponse) => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const { signal } = controller;
    const favVersion = favoritesVersion.current;
    await Promise.all([
      API.getAgentModelOptions({ signal }), updated ?? API.getAgentSessionDefaults({ signal }),
    ]).then(([options, defaults]) => {
      if (!signal.aborted) {
        const label = createProviderLabel(options.provider_groups.map((group) => group.provider_name));
        const groups = options.provider_groups.map((group) => ({
          ...group, provider_name: label(group.provider_id, group.provider_name),
        }));
        setData(old => ({
          options: {
            ...options,
            provider_groups: groups,
            favorites: old && favoritesVersion.current !== favVersion ? old.options.favorites : options.favorites,
          },
          defaults,
        }));
        setError("");
      }
    }, (err: unknown) => {
      if (!signal.aborted) {
        setData(null);
        setError(errMsg(err));
      }
    });
  }, []);
  useEffect(() => {
    void load();
    return () => request.current?.abort();
  }, [load]);

  useEffect(() => {
    void loadStatus();
  }, [loadStatus]);

  async function run(action: () => Promise<void>, permissionOnly = false) {
    if (!permissionOnly) setBusy(true);
    setError("");
    try {
      // 权限保存期间仍可选择模型，后续写入按顺序执行，避免旧响应覆盖新默认值。
      if (permissionSave) await permissionSave;
      await action();
      return true;
    } catch (err) {
      setError(errMsg(err));
      return false;
    } finally {
      if (permissionOnly) setPermissionSave(null);
      else setBusy(false);
    }
  }

  const refreshAgents = useCallback(async () => {
    await load();
    voidCall(useConfigStatusStore.getState().refresh());
  }, [load]);

  async function afterChange() {
    await refreshAgents();
    void loadStatus();
  }

  async function saveDirect(req: CreateAgentRequest) {
    if (permissionSave) await permissionSave;
    const edit = dialog?.edit;
    if (edit) {
      await API.updateAgent(edit.id, {
        display_name: req.display_name, models: req.models,
        cli_path: req.cli_path, cli_args: req.cli_args,
        account_ref: req.account_ref, account_label: req.account_label, plan_tier: req.plan_tier,
      });
    } else {
      await API.createAgent(req);
    }
    await afterChange();
  }

  if (!data) return error ? (
    <div role="alert">{error} <Button variant="outline" onClick={() => void load()}>{t("common:retry")}</Button></div>
  ) : <AgentSettingsSkeleton />;

  const { options: { agents, provider_groups: groups }, defaults } = data;
  async function save(patch: AgentSessionConfigPatch) {
    const permissionOnly = "permission_mode" in patch;
    const result = run(async () => {
      const updated = await API.updateAgentSessionDefaults(patch);
      if ("agent_id" in patch || "reasoning_effort" in patch || updated.agent_id !== defaults.agent_id ||
          (updated.agent_id !== null && !agents.some(agent => agent.id === updated.agent_id))) {
        await load(updated);
      } else setData(old => old && { ...old, defaults: updated });
      voidCall(useConfigStatusStore.getState().refresh());
    }, permissionOnly);
    if (permissionOnly) setPermissionSave(result);
    return result;
  }

  const changeEditor = (next: typeof editor) => confirmLeave(() => {
    setOpen(next !== null);
    if (next) setEditor(next);
    setError("");
  }, { scope: "agent-target" });

  const editing = typeof editor === "object" ? editor : null;
  function renderCard(agent: Agent) {
    const provider = agent.source_kind === "provider";
    return (
      <AgentCard key={agent.id} agent={agent} active={agent.id === defaults.agent_id}
        statuses={statuses} onRepaired={refreshAgents}
        group={groups.find(g => g.provider_id === agent.provider_id)} busy={busy}
        onEdit={() => {
          if (provider) changeEditor(agent);
          else {
            setDialog({ edit: agent, initial: agent });
            setOpen(true);
          }
        }}
        onPromote={() => void run(async () => { await API.setDefaultAgent(agent.id); await afterChange(); })}
        onDelete={() => setRemove(agent)} />
    );
  }

  const cancel = () => changeEditor(null);
  const sources = typeof editor === "string" && (
    <AgentSources selected={editor} groups={groups} statuses={statuses} onSelect={changeEditor} onClose={cancel}
      onConnect={(initial, preset) => setDialog({ initial, preset })} />
  );

  function resetEditor() {
    setDialog(null);
    setEditor(null);
  }

  const modalProps = dialog ? {
    initial: dialog.initial,
    preset: dialog.preset,
    onSubmit: saveDirect,
    onClose: () => setOpen(false),
    onCancel: editor ? () => setDialog(null) : undefined,
  } : { busy, onClose: cancel };

  return (
    <section className="mx-auto flex w-full max-w-5xl flex-col gap-5">
      {agents.length > 0 && <ConfigIssueNotice issues={issues} />}
      {inUseUpdates.length > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-primary/[0.05] px-4 py-3 text-sm ring-1 ring-primary/20">
          <span>{t("agent_cli_banner_updates", { names: inUseUpdates.map(engine => engine.display_name).join(", ") })}</span>
          <Link className="font-medium text-primary hover:underline" href={settingsSectionPath("agent-harness")}>
            {t("agent_cli_banner_go_update")} →
          </Link>
        </div>
      )}
      {error && !editor && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {agents.length > 0 && (
        <SessionDefaults {...data} savingPermission={permissionSave !== null} busy={busy} save={save}
          onFavoritesChange={favorites => {
            favoritesVersion.current += 1;
            setData(old => old && { ...old, options: { ...old.options, favorites } });
          }} />
      )}
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-xl font-semibold tracking-tight">
          {t("settings_arcreel_agent")}{" "}
          {agents.length > 0 && <span className="text-sm font-normal text-muted-foreground">· {agents.length}</span>}
        </h2>
        <Button data-onboarding="agent-add" variant={agents.length ? "default" : "ghost"} disabled={busy}
          onClick={() => changeEditor(groups.length ? "provider" : "oauth")}><Plus aria-hidden />{t("add_credential")}</Button>
      </div>
      {agents.length === 0 ? (
        <AgentWelcome statuses={statuses} hasProviders={groups.length > 0} onSelect={changeEditor} />
      ) : (
        <div className="grid grid-cols-1 items-start gap-4 @2xl/page:grid-cols-2">{agents.map(renderCard)}</div>
      )}
      {(dialog || editor) && (
        <AddCredentialModal open={open} mode={editing || dialog?.edit ? "edit" : "create"} onClosed={resetEditor} {...modalProps}>
          {editor && (editing || (editor === "provider" && groups.length > 0) ? (
            <ProviderTarget statuses={statuses} groups={groups} agent={editing} busy={busy} error={error} cancel={cancel}
              save={req => run(async () => {
                if (editing) await API.updateAgent(editing.id, req);
                else await API.createAgent({ ...req, source_kind: "provider" });
                setOpen(false);
                await afterChange();
              })}>
              {sources}
            </ProviderTarget>
          ) : (
            <>
              <DialogBody className="flex flex-col gap-5">
                {sources}
                {editor === "provider" && <p className="text-sm">{t("agent_no_compatible")}{" "}
                  <Link className="text-primary underline" href={textProviders}>{t("provider_enable")} →</Link>
                </p>}
              </DialogBody>
              <DialogFooter><Button variant="outline" onClick={cancel}>{t("common:cancel")}</Button></DialogFooter>
            </>
          ))}
        </AddCredentialModal>
      )}
      <AlertDialog open={!!remove} onOpenChange={(open) => { if (!open && !busy) setRemove(null); }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("cred_delete_confirm_title")}</AlertDialogTitle>
            <AlertDialogDescription>{t("cred_delete_confirm", { name: remove?.display_name })}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={busy}>{t("common:cancel")}</AlertDialogCancel>
            <AlertDialogAction variant="destructive" disabled={busy} onClick={() => void run(async () => {
              if (!remove) return;
              await API.deleteAgent(remove.id);
              setRemove(null);
              await afterChange();
            })}>{t("cred_delete_action")}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  );
}

interface SourceProps {
  selected: Source;
  groups: AgentProviderGroup[];
  statuses: CliEngineStatus[] | null;
  onClose: () => void;
  onSelect: (source: Source) => void;
  onConnect: (initial: CreateAgentRequest, preset?: AcpRegistryEntry) => void;
}

function AgentSources({ selected, groups, statuses, onSelect, onConnect, onClose }: SourceProps) {
  const { t } = useTranslation("dashboard");
  const prefix = useId();
  const options = oauthEngines.map((engine) => ({
    ...engine, status: statuses?.find((item) => item.engine_kind === engine.kind),
  }));
  const missing = options.filter(({ status }) => status && !status.installed).length;
  const sources = [
    { id: "provider", icon: Bot, title: t("agent_provider_group"), description: t("agent_provider_hint"),
      meta: groups.length ? null : t("agent_provider_empty") },
    { id: "oauth", icon: UserCheck, title: t("agent_auth_mode_subscription"), description: t("agent_oauth_hint"),
      meta: missing ? t("agent_missing_cli_count", { count: missing }) : null },
    { id: "local_acp", icon: Terminal, title: t("agent_auth_mode_local_acp"), description: t("agent_acp_hint"), meta: null },
  ] as const;

  return (
    <>
      <div role="group" aria-label={t("agent_auth_mode_label")} className={sourceGrid}>
        {sources.map(({ id, icon: Icon, title, description, meta }) => (
          <button type="button" key={id} aria-label={title} aria-pressed={selected === id}
            aria-describedby={`${prefix}-${id}-desc`}
            onClick={() => { if (selected !== id) onSelect(id); }}
            className={cn("sg-card-interactive surface-raised flex min-w-0 flex-col gap-2 p-4 text-left text-xs text-muted-foreground",
              selected === id ? "ring-2 ring-primary bg-primary/[0.04]" : "ring-1 ring-border/60")}>
            <Icon aria-hidden className="size-5 text-primary" />
            <span className="text-sm font-semibold text-foreground">{title}</span>
            <span id={`${prefix}-${id}-desc`} className="wrap-anywhere">
              {description}
              {meta && <span className="mt-1 block text-foreground">{meta}</span>}
            </span>
          </button>
        ))}
      </div>
      {selected === "oauth" && (
        <div className={cn("sg-settings-enter", sourceGrid)}>
          {options.map(({ kind, name, Icon, plan, status }) => (
            <article key={kind} aria-label={name}
              className="sg-card-interactive surface-raised flex min-w-0 flex-col gap-2 p-4 text-sm ring-1 ring-border/60">
              <h3 className="flex items-center gap-2 font-semibold"><Icon aria-hidden className="size-5 shrink-0" />{name}</h3>
              <span className="text-xs text-muted-foreground">{t(plan)}</span>
              {status && !status.installed && (
                <Link className="text-xs text-primary hover:underline" href={settingsSectionPath("agent-harness")} onClick={onClose}>
                  {t("agent_cli_not_installed")} · Agent → Harness
                </Link>
              )}
              <Button className="mt-auto" variant="outline" size="sm"
                onClick={() => onConnect({ engine_kind: kind, source_kind: "oauth" })}>
                {t(status?.can_install && !status.installed ? "agent_install_and_connect" : "agent_connect_account")}
              </Button>
            </article>
          ))}
        </div>
      )}
      {selected === "local_acp" && <AcpQuickStart onConnect={onConnect} />}
    </>
  );
}

function AcpQuickStart({ onConnect }: Pick<SourceProps, "onConnect">) {
  return (
    <div className="sg-settings-enter surface-raised flex flex-col gap-3 p-4 ring-1 ring-border/60">
      <AcpPresetPicker
        onSelect={(entry) => onConnect({
          engine_kind: "acp", source_kind: "local_acp", preset_id: entry?.entry_id ?? ACP_CUSTOM_PRESET_ID,
          display_name: entry?.display_name, cli_path: entry?.command, cli_args: entry?.args,
        }, entry ?? undefined)}
      />
    </div>
  );
}

interface DefaultProps extends Sources {
  onFavoritesChange: (favorites: string[]) => void;
  busy: boolean;
  save: (patch: AgentSessionConfigPatch) => Promise<boolean>;
}

const textProviders = settingsSectionPath("providers", { cap: "text" });

function repairPath({ health_status, provider_id }: Agent) {
  if (health_status === "engine_unavailable") return settingsSectionPath("agent-harness");
  if (health_status === "provider_deleted" || !provider_id) return textProviders;
  const custom = /^custom-(\d+)$/.exec(provider_id);
  return providerSettingsPath(custom ? { custom: Number(custom[1]) } : { preset: provider_id });
}

function Wave({ className }: { className: string }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 560 140" preserveAspectRatio="none" fill="none" stroke="currentColor"
      strokeWidth=".7" className={cn("pointer-events-none absolute right-0 top-0 text-primary opacity-10", className)}>
      {Array.from({ length: 28 }, (_, i) => (
        <path key={i} d={`M0 70 C105 70 130 ${156 - i * 4} 236 ${74 - i * 0.7} S380 ${i * 4 - 40} 455 ${65 + i * 2} S540 65 590 68`} />
      ))}
    </svg>
  );
}

function AgentWelcome({ hasProviders, onSelect, statuses }: Pick<SourceProps, "onSelect" | "statuses"> & { hasProviders: boolean }) {
  const { t } = useTranslation("dashboard");
  const path = "surface-raised flex min-w-0 flex-col items-start gap-3 p-5 ring-1 ring-border/60";
  const cta = "h-auto min-h-8 max-w-full whitespace-normal";
  const tile = "grid size-11 place-items-center rounded-xl bg-primary/10 text-primary";
  return (
    <>
      <div className="relative flex flex-col items-center gap-3 py-5 text-center">
        <Wave className="h-32 w-full" />
        <div className="relative mb-3 grid size-16 place-items-center rounded-full bg-primary/10 shadow-sm">
          <div className="scale-200"><BrandOrb /></div>
        </div>
        <h3 className="text-2xl font-semibold tracking-tight">{t("agent_welcome")}</h3>
        <p className="text-sm text-muted-foreground">{t("agent_welcome_hint")}</p>
        <div className="mt-2 flex flex-wrap justify-center gap-2">
          {harnesses.map(({ kind, name, Icon }) => {
            const status = statuses?.find(item => item.engine_kind === kind);
            const label = status && t(status.installed ? "agent_cli_installed" : "agent_cli_not_installed");
            return (
              <span key={kind} role="img" aria-label={name} title={label}
                className={cn("inline-flex items-center gap-2 rounded-full bg-muted px-3 py-1.5 text-sm",
                  status && !status.installed && "text-muted-foreground")}>
                <Icon aria-hidden className="size-5" />{name}
                {status?.installed && <CheckCircle2 aria-hidden className="size-3.5 text-good" />}
              </span>
            );
          })}
        </div>
        {statuses && !statuses.some(status => status.installed) && (
          <p className="text-xs text-muted-foreground">
            {t("agent_welcome_no_harness")}{" "}
            <Link className="text-primary hover:underline" href={settingsSectionPath("agent-harness")}>
              {t("agent_welcome_prepare")} →
            </Link>
          </p>
        )}
      </div>
      <div className="mx-auto grid w-full max-w-2xl grid-cols-1 gap-4 @xl/page:grid-cols-2">
        <div data-onboarding="agent-direct" className={path}>
          <div className="flex items-center justify-between gap-2">
            <span className={tile}><Terminal aria-hidden className="size-5" /></span>
            <span className="rounded-full bg-primary/12 px-2 py-0.5 text-xs font-medium text-primary">
              {t("onboarding:recommended_badge")}
            </span>
          </div>
          <h3 className="text-base font-semibold">{t("agent_start_direct_title")}</h3>
          <p className="mb-2 flex-1 text-sm leading-relaxed text-muted-foreground">{t("agent_start_account")}</p>
          <Button className={cta} onClick={() => onSelect("oauth")}>
            {t("agent_start_connect")}
          </Button>
        </div>
        <div data-onboarding="agent-start" className={path}>
          <span className={tile}><KeyRound aria-hidden className="size-5" /></span>
          <h3 className="text-base font-semibold">{t("agent_start_provider_title")}</h3>
          <p className="mb-2 flex-1 text-sm leading-relaxed text-muted-foreground">{t("agent_start_setup")}</p>
          {hasProviders
            ? <Button variant="outline" className={cta} onClick={() => onSelect("provider")}>{t("agent_start_provider")}</Button>
            : <Link className={buttonVariants({ variant: "outline", className: cta })} href={textProviders}>{t("agent_start_key")}</Link>}
        </div>
      </div>
    </>
  );
}

interface TestTray {
  phase: "probing" | "sending" | "done";
  reply: string;
  result?: AgentTestResult;
  error?: string;
}

function useAgentTest(id: number) {
  const [tray, setTray] = useState<TestTray | null>(null);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  function dismiss() {
    request.current?.abort();
    request.current = null;
    setTray(null);
  }

  function send() {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const { signal } = controller;
    setTray({ phase: "probing", reply: "" });
    void API.streamTestAgent(id, {
      signal,
      onStatus(phase) {
        if (!signal.aborted) setTray(prev => prev && { ...prev, phase });
      },
      onDelta(text) {
        if (!signal.aborted) setTray(prev => prev && { ...prev, reply: prev.reply + text });
      },
      onDone(result) {
        if (!signal.aborted) setTray({ phase: "done", reply: result.reply, result });
      },
    }).catch((err: unknown) => {
      if (!signal.aborted) setTray(prev => prev && { ...prev, phase: "done", error: errMsg(err) });
    });
  }

  return { tray, send, dismiss, running: tray !== null && tray.phase !== "done" };
}

function TestReply({ tray, dismiss }: { tray: TestTray; dismiss: () => void }) {
  const { t } = useTranslation("dashboard");
  const { phase, result, reply } = tray;
  const success = result?.overall === "ok";
  const code = result?.diagnosis;
  const diagnosis = code && code !== "unknown"
    ? t([`diagnosis_${code}`, `agent_health_${code}`, `pm_test_error_hint_${code}`], { defaultValue: "" }) : "";
  const error = tray.error ?? result?.error;
  return (
    <div role="status" className="surface-well rounded-xl px-3 py-2.5 text-xs wrap-anywhere">
      {phase === "done" ? (
        <div className="flex items-center justify-between gap-2">
          <span className={cn("font-medium tabular-nums", success ? "text-good" : "text-destructive")}>
            {success ? t("cred_test_connected", { seconds: (result.latency_ms / 1000).toFixed(1) }) : t("test_fail")}
          </span>
          <Button variant="ghost" size="icon-xs" aria-label={t("common:close")} onClick={dismiss}><X /></Button>
        </div>
      ) : (
        <div className="flex min-h-6 items-center gap-2 text-muted-foreground">
          <AgentActivitySkeleton />
          {t(phase === "probing" ? "cred_test_probing" : "pm_test_status_running")}
        </div>
      )}
      {reply && <p className="mt-1 whitespace-pre-wrap">{reply}</p>}
      {diagnosis && <p className="mt-1">{diagnosis}</p>}
      {error && error !== code && error !== diagnosis && <p className="mt-1 text-muted-foreground">{error}</p>}
    </div>
  );
}

function AgentCard({ agent, group, active, busy, statuses, onRepaired, onEdit, onPromote, onDelete }: {
  statuses: SourceProps["statuses"];
  onRepaired: () => Promise<void>;
  agent: Agent;
  group?: AgentProviderGroup;
  active: boolean;
  busy: boolean;
  onEdit: () => void;
  onPromote: () => void;
  onDelete: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const { health_status: health } = agent;
  const provider = agent.source_kind === "provider";
  const local = agent.source_kind === "local_acp";
  const harness = !local && health === "engine_unavailable"
    ? statuses?.find(item => item.engine_kind === agent.engine_kind) : undefined;
  const missing = harness && (isHarnessJobRunning(harness.job) || (harness.can_install && !harness.installed))
    ? harness : undefined;
  const job = useHarnessJob(missing, onRepaired);
  const engine = agentHarness(agent)?.name ?? "ACP";
  const subtitle = provider
    ? [group?.provider_name ?? agent.provider_display_name, engine, t("provider_model_count", { count: agent.eligible_models.length })]
        .filter(Boolean).join(" · ")
    : local ? [agent.cli_path, ...(agent.cli_args ?? [])].filter(Boolean).join(" ")
    : [agent.account_label, agent.plan_tier].filter(Boolean).join(" · ") || engine;
  const source = provider
    ? group?.plan_label || t(`agent_billing_mode_${agent.billing_mode}`)
    : local ? t("agent_local") : [engine, t("agent_subscription")].join(" · ");
  const status = health !== "ready" && (
    <span className="inline-flex items-center gap-1 text-xs text-destructive">
      <CircleAlert aria-hidden className="size-3.5 shrink-0" />{t(`agent_health_${health}`)}
    </span>
  );
  const { tray, send, dismiss, running } = useAgentTest(agent.id);
  const actions = (
    <div className="ml-auto flex flex-wrap items-center gap-1.5">
      {!running && missing ? (
        <HarnessInstall name={missing.display_name} job={job} />
      ) : !running && health !== "ready" ? (
        <Link className={buttonVariants({ variant: "destructive", size: "sm" })} href={repairPath(agent)}>
          {t(`agent_repair_${health}`)}
        </Link>
      ) : (
        <Button variant="outline" size="sm" disabled={busy && !running} onClick={running ? dismiss : send}>
          {running ? t("pm_test_stop") : <><Play aria-hidden />{t("cred_test_send_label")}</>}
        </Button>
      )}
      <DropdownMenu>
        <DropdownMenuTrigger disabled={busy} aria-label={t("credential_more_actions", { name: agent.display_name })}
          render={<Button variant="ghost" size="icon-sm" />}>
          <Ellipsis aria-hidden />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-auto">
          <DropdownMenuItem onClick={onEdit}><Pencil />{t("cred_edit_label")}</DropdownMenuItem>
          {!active && health === "ready" && <DropdownMenuItem onClick={onPromote}><Star />{t("agent_set_default")}</DropdownMenuItem>}
          <DropdownMenuItem variant="destructive" onClick={onDelete}><Trash2 />{t("cred_delete_label")}</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );
  return (
    <article aria-label={agent.display_name} className="surface-raised flex min-w-0 flex-col gap-4 p-4 ring-1 ring-border/60">
      <div className="flex items-center gap-3">
        <span aria-hidden className="grid size-9 shrink-0 place-items-center rounded-xl bg-muted shadow-sm ring-1 ring-border/60">
          <AgentIcon agent={agent} className="size-5" />
        </span>
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h3 className="truncate font-semibold" title={agent.display_name}>{agent.display_name}</h3>
            {active && <span className="inline-flex shrink-0 items-center gap-1 text-xs text-primary">
              <span className="size-1.5 rounded-full bg-primary" />{t("default_label")}
            </span>}
          </div>
          <p className="truncate text-sm text-muted-foreground" title={subtitle}>{subtitle}</p>
        </div>
      </div>
      <div className="mt-auto flex flex-wrap items-center justify-between gap-2">
        {status || <span className="truncate text-xs text-muted-foreground" title={source}>{source}</span>}
        {actions}
      </div>
      {tray && <TestReply tray={tray} dismiss={dismiss} />}
    </article>
  );
}

const protocolLabels: Record<AgentWireProtocol, string> = {
  anthropic: "Anthropic",
  openai_responses: "OpenAI Responses",
  openai_chat: "OpenAI Chat",
  gemini: "Gemini",
};

function providerHarnesses(group: AgentProviderGroup, statuses: SourceProps["statuses"]) {
  const kinds = new Set(group.models.flatMap(model => model.engine_options.map(route => route.engine_kind)));
  const options = [...kinds].map(kind => {
    const harness = harnesses.find(h => h.kind === kind);
    const models = group.models.flatMap(model => {
      const protocols = model.engine_options.filter(route => route.engine_kind === kind)
        .map(route => protocolLabels[route.wire_protocol]);
      return protocols.length ? [{ ...model, protocols }] : [];
    });
    return {
      status: statuses?.find(item => item.engine_kind === kind),
      kind, name: harness?.name ?? kind, Icon: harness?.Icon ?? Bot, models,
      protocols: [...new Set(models.flatMap(model => model.protocols))],
      coversAll: models.length === group.models.length,
    };
  });
  // Match preferred_engine_for_provider_group. Keep a full-coverage first default, then break ties by Harness.
  const first = group.models[0]?.default_engine_kind;
  const priority = (option: typeof options[number]) => {
    if (option.coversAll && option.kind === first) return 0;
    if (option.kind === "pi") return 1;
    if (option.kind === "claude_code") return 2;
    return 3;
  };
  return options.sort((a, b) => b.models.length - a.models.length || priority(a) - priority(b));
}

type ProviderHarness = ReturnType<typeof providerHarnesses>[number];

function HarnessCoverage({ options, selected, total, disabled, onChange }: {
  options: ProviderHarness[];
  selected: ProviderHarness;
  total: number;
  disabled: boolean;
  onChange: (kind: string) => void;
}) {
  const { t } = useTranslation("dashboard");
  const hintId = useId();
  const missingTag = ({ status }: ProviderHarness) => status && !status.installed && (
    <span className="rounded-md bg-muted px-1.5 py-0.5 text-xs font-normal text-muted-foreground">{t("agent_cli_not_installed")}</span>
  );
  const coverage = (option: ProviderHarness) => option.coversAll
    ? t("agent_harness_all_models", { total })
    : t("agent_harness_some_models", { available: option.models.length, total });
  if (options.length === 1) {
    return (
      <p className="flex items-center gap-2 text-xs text-muted-foreground">
        {missingTag(selected)}
        <selected.Icon aria-hidden className="size-4 shrink-0" />
        <span>{selected.name} · {coverage(selected)} · {t("agent_harness_api", { protocols: selected.protocols.join(" · ") })}</span>
      </p>
    );
  }
  const piCoversAll = options.some(option => option.kind === "pi" && option.coversAll);
  return (
    <div className="flex flex-col gap-1.5">
      <span className="text-sm font-medium">{t("agent_engine_override_label")}</span>
      <RadioGroup aria-label={t("agent_engine_override_label")} value={selected.kind} disabled={disabled}
        onValueChange={onChange} aria-describedby={selected.coversAll ? undefined : hintId}
        className="gap-0 divide-y divide-border/60 rounded-xl border border-border/70">
        {options.map(option => (
          <Label key={option.kind} className={cn(
            "grid cursor-pointer grid-cols-[auto_auto_auto_1fr] items-center gap-x-2 gap-y-1 px-3 py-2 first:rounded-t-xl last:rounded-b-xl hover:bg-muted/60 has-focus-visible:ring-2 has-focus-visible:ring-ring @xl/page:grid-cols-[auto_auto_auto_auto_1fr]",
            option === selected && "bg-primary/[0.06]",
          )}>
            <RadioGroupItem value={option.kind} />
            <option.Icon aria-hidden className="size-5 shrink-0" />
            <span className="flex flex-wrap items-center gap-1.5 text-sm font-medium">{option.name}{missingTag(option)}</span>
            <span className={cn("justify-self-start rounded-md px-1.5 py-0.5 text-xs tabular-nums",
              option.coversAll ? "bg-primary/10 text-primary" : "bg-muted text-muted-foreground")}>
              {coverage(option)}
            </span>
            <span className="col-start-3 -col-end-1 text-xs text-muted-foreground @xl/page:col-start-auto @xl/page:text-right">
              {option.protocols.join(" · ")}
            </span>
          </Label>
        ))}
      </RadioGroup>
      {!selected.coversAll && (
        <p role="note" id={hintId} className="text-xs leading-relaxed text-muted-foreground">
          {t("agent_harness_partial_hint", { available: selected.models.length, total })}{" "}
          {t(piCoversAll ? "agent_harness_use_pi" : "agent_harness_add_another")}
        </p>
      )}
    </div>
  );
}

function ProviderTarget({ groups, agent, statuses, busy, save, error, cancel, children }: {
  statuses: SourceProps["statuses"];
  children: ReactNode;
  cancel: () => void;
  error: string;
  groups: AgentProviderGroup[];
  agent: Agent | null;
  busy: boolean;
  save: (req: CreateAgentRequest) => Promise<boolean>;
}) {
  const { t } = useTranslation("dashboard");
  const [provider, setProvider] = useState(agent?.provider_id);
  const [name, setName] = useState(agent?.display_name ?? "");
  const [engine, setEngine] = useState(agent?.engine_kind);
  const [subset, setSubset] = useState(agent?.models ?? null);
  const group = provider ? groups.find(item => item.provider_id === provider) : groups[0];
  const providers = groups.map(item => ({ value: item.provider_id, label: item.provider_name }));
  if (agent?.provider_id && !groups.some(item => item.provider_id === agent.provider_id)) {
    providers.unshift({ value: agent.provider_id, label: agent.provider_display_name ?? t("providers") });
  }
  const options = group ? providerHarnesses(group, statuses) : [];
  const selected = options.find(option => option.kind === engine) ?? options[0];
  const kind = selected?.kind;
  const missing = selected?.status && (isHarnessJobRunning(selected.status.job) || !selected.status.installed)
    ? selected.status : undefined;
  const job = useHarnessJob(missing && (isHarnessJobRunning(missing.job) || missing.can_install) ? missing : undefined);
  const models = selected?.models ?? [];
  const choices = models.filter(m => !subset || subset.includes(m.model_id));
  const providerChanged = provider !== agent?.provider_id;
  const subsetChanged = subset !== (agent?.models ?? null) &&
    (!subset || !agent?.models || subset.length !== agent.models.length || subset.some(id => !agent.models?.includes(id)));
  const routeChanged = providerChanged || engine !== agent?.engine_kind || subsetChanged;
  const pin = agent?.wire_protocol;
  const supportsPin = (m: AgentProviderGroup["models"][number]) =>
    m.engine_options.some(r => r.engine_kind === kind && r.wire_protocol === pin);
  // After changing the route, a legacy protocol pin must not silently narrow the selected models.
  const compatible = choices.every(supportsPin);
  const fields: CreateAgentRequest = {};
  if (!agent || name.trim() !== agent.display_name) fields.display_name = name.trim() || group?.provider_name;
  if (group && (!agent || routeChanged)) {
    if (!agent || providerChanged) fields.provider_id = group.provider_id;
    if (!agent || kind !== agent.engine_kind) fields.engine_kind = kind;
    if (agent && subsetChanged) fields.models = subset ? choices.map(m => m.model_id) : null;
    if (!agent || providerChanged || (pin && !compatible)) fields.wire_protocol = null;
  }
  const apply = () => save(fields);
  const dirty = agent ? Object.keys(fields).length > 0 : !!name || routeChanged;
  const renameOnly = agent && !routeChanged;
  const canSave = !job.active && !job.pending && (renameOnly ? dirty && !!name.trim() : choices.length > 0);
  useLeaveGuard({ scope: "agent-target", dirty, saving: busy, save: canSave ? apply : null });
  const link = !group ? textProviders : providerSettingsPath(group.credential_type === "custom"
    ? { custom: group.credential_id } : { preset: group.provider_id });

  return (
    <>
      <DialogBody>
        <div className="flex min-w-0 flex-col gap-4">
          {children}
          {(!agent || providers.length > 1 || !group) && (
            <AgentChoice label={t("providers")} value={provider ?? group?.provider_id ?? ""}
              items={providers} disabled={busy || providers.length === 1}
              onChange={id => { setProvider(id); setEngine(undefined); setSubset(null); }} />
          )}
          {agent && <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
            <span className="text-muted-foreground wrap-anywhere">
              {group ? [
                providers.length === 1 && group.provider_name, group.plan_label, group.credential_label,
                t("agent_billing_mode_" + group.billing_mode),
              ].filter(Boolean).join(" · ") : t(`agent_health_${agent.health_status}`)}
            </span>
            <Link className="text-primary underline underline-offset-4" href={link}>{t("agent_manage_provider")}</Link>
          </div>}
          {group && selected && (
            <HarnessCoverage options={options} selected={selected} total={group.models.length} disabled={busy}
              onChange={id => { setEngine(id); setSubset(null); }} />
          )}
          {missing && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-warn/8 px-3 py-2.5 text-sm ring-1 ring-warn/25">
              <span>{t("agent_harness_required", { name: missing.display_name })}</span>
              {missing.can_install ? <HarnessInstall name={missing.display_name} job={job} /> : (
                <Link href={settingsSectionPath("agent-harness")} className="text-xs text-primary hover:underline">
                  {t("agent_harness_manual")} →
                </Link>
              )}
            </div>
          )}
          <label className="text-sm font-medium">{t("display_name")}
            <Input value={name} placeholder={group?.provider_name ?? agent?.display_name} onChange={e => setName(e.target.value)} />
          </label>
          {agent && group && selected && (
            <details open={!!agent.models?.length}>
              <summary className="cursor-pointer text-sm font-medium">{t("agent_limit_models")}</summary>
              <div className="mt-3 flex flex-wrap gap-2">
                <Button size="sm" variant={subset ? "outline" : "secondary"} aria-pressed={!subset}
                  onClick={() => setSubset(null)}>{t("agent_all_models")}</Button>
                {models.map(({ model_id: id, display_name, protocols }) => {
                  const included = !!subset?.includes(id);
                  return <Button key={id} size="sm" variant={included ? "secondary" : "outline"} aria-pressed={included}
                    className="h-auto min-h-7 max-w-full flex-wrap whitespace-normal wrap-anywhere"
                    onClick={() => {
                      const next = included ? subset?.filter(m => m !== id) : [...(subset ?? []), id];
                      setSubset(next?.length ? next : null);
                    }}>
                    {display_name || id}
                    {selected.protocols.length > 1 && (
                      <span className="text-[11px] font-normal text-muted-foreground">{protocols.join(" · ")}</span>
                    )}
                  </Button>;
                })}
              </div>
            </details>
          )}
          {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        </div>
      </DialogBody>
      <DialogFooter>
        <p className="mr-auto text-xs text-muted-foreground">{t("agent_defaults_hint")}</p>
        <Button variant="outline" disabled={busy} onClick={cancel}>{t("common:cancel")}</Button>
        <Button disabled={busy || !canSave} onClick={() => void apply()}>{t(agent ? "common:save" : "common:add")}</Button>
      </DialogFooter>
    </>
  );
}

function SessionDefaults(props: DefaultProps & { savingPermission: boolean }) {
  const { t } = useTranslation("dashboard");
  const { defaults, busy, save } = props;
  const current = defaults.permission_mode;
  const caps = defaults.capabilities;
  const row = "flex flex-col gap-3 p-4 @3xl/page:flex-row @3xl/page:items-center @3xl/page:justify-between";
  return (
    <section>
      <h2 className="mb-3 text-xl font-semibold tracking-tight">{t("agent_new_sessions")}</h2>
      <div className="surface-raised divide-y divide-border/60 ring-1 ring-border/60">
        <div className={row}>
          <div>
            <h3 className="text-sm font-medium">{t("default_model")}</h3>
            <p className="mt-1 text-xs text-muted-foreground">{t("agent_default_model_hint")}</p>
          </div>
          <div className="flex min-w-0 items-center gap-2">
            <AgentModelSelector mode="settings" sessionConfig={defaults} options={props.options}
              disabled={busy} onSwitchConfig={save} onFavoritesChange={props.onFavoritesChange} />
          </div>
        </div>
        <div className={row}>
          <div>
            <h3 className="text-sm font-medium">{t("agent_default_session_permission")}</h3>
            <p className="mt-1 text-xs text-muted-foreground">
              {current === "auto" && caps?.native_auto ? t("agent_auto_native") : t(`agent_permission_desc_${current.replaceAll("-", "_")}`)}
              {defaults.permission_fallback_reason && (
                <>
                  {" "}
                  {defaults.permission_fallback_reason === "root_prohibits_full_access"
                    ? t("agent_permission_fallback_root")
                    : t("agent_permission_fallback")}
                </>
              )}
            </p>
          </div>
          <div className="min-w-0 py-1">
            <SegmentedControl variant="square" className="max-w-full [&_button]:min-w-0 [&_button]:px-2 [&_.sg-seg-label]:truncate" label={t("agent_default_session_permission")} value={current}
              options={ALL_PERMISSION_MODES.map(mode => ({
                value: mode,
                label: t(`agent_permission_mode_${mode.replaceAll("-", "_")}`),
                disabled: busy || props.savingPermission || (!!caps && (!caps.supported_permission_modes.includes(mode) ||
                  (mode === "approval-required" && !caps.enforces_approval_required))),
              }))}
              onChange={mode => { if (mode !== current) void save({ permission_mode: mode }); }}
            />
          </div>
        </div>
      </div>
    </section>
  );
}
