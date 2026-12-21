import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { Bot, Check, ChevronDown, CircleAlert, Ellipsis, Gauge, KeyRound, Pencil, Play, Plus, Star, Terminal, Trash2, UserCheck, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { AgentActivitySkeleton, AgentSettingsSkeleton } from "@/components/studio/shared/StudioSkeleton";
import { DialogBody, DialogFooter } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import Antigravity from "@lobehub/icons/es/Antigravity/components/Mono";
import Claude from "@lobehub/icons/es/Claude/components/Color";
import Codex from "@lobehub/icons/es/Codex/components/Color";
import Pi from "@lobehub/icons/es/Pi/components/Mono";
import { ProviderIcon } from "@/components/shared/model-config/ProviderIcon";
import { BrandOrb } from "@/components/ui/orb";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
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
import { useConfigStatusStore, useSectionConfigIssues } from "@/stores/config-status-store";
import { ALL_PERMISSION_MODES, type CliEngineStatus, type AgentSessionConfigPatch, type AgentSessionDefaultsResponse } from "@/types";
import type {
  AcpRegistryEntry, Agent, AgentProviderGroup, CreateAgentRequest, AgentTestResult,
} from "@/types/agent/agent-connection";
import { DEFAULT_AGENT_REASONING_EFFORTS, selectedEffort } from "@/types/agent/agent-connection";
import { errMsg, voidCall } from "@/utils/async";
import { createProviderLabel } from "@/utils/providers/provider-models";

import { ACP_CUSTOM_PRESET_ID, AcpPresetPicker } from "./AcpLocalCommandEditor";
import { AddCredentialModal } from "./AddCredentialModal";
import { AgentChoice } from "./AgentChoice";

interface Sources {
  agents: Agent[];
  groups: AgentProviderGroup[];
  defaults: AgentSessionDefaultsResponse;
}

type Source = "provider" | "oauth" | "local_acp";
const oauthEngines = [
  { kind: "claude_code", name: "Claude Code", Icon: Claude, plan: "Claude Pro / Max" },
  { kind: "codex", name: "Codex", Icon: Codex, plan: "ChatGPT Plus / Pro" },
  { kind: "acp", name: "Antigravity", Icon: Antigravity, plan: "Google Antigravity" },
];
const harnesses = [...oauthEngines, { kind: "pi", name: "Pi", Icon: Pi }];
const sourceGrid = "grid grid-cols-1 gap-3 @xl/page:grid-cols-3";

export function CredentialsSection() {
  const { t } = useTranslation("dashboard");
  const issues = useSectionConfigIssues("arcreel-agent");
  const [data, setData] = useState<Sources | null>(null);
  const [open, setOpen] = useState(false);
  const [editor, setEditor] = useState<Source | Agent | null>(null);
  const [statuses, setStatuses] = useState<CliEngineStatus[] | null>(null);
  const [dialog, setDialog] = useState<{ edit?: Agent; preset?: AcpRegistryEntry; initial: CreateAgentRequest } | null>(null);
  const [remove, setRemove] = useState<Agent | null>(null);
  const [busy, setBusy] = useState(false);
  const [permissionSave, setPermissionSave] = useState<Promise<boolean> | null>(null);
  const [error, setError] = useState("");
  const confirmLeave = useConfirmLeave();
  const request = useRef<AbortController | null>(null);
  const load = useCallback(async (updated?: AgentSessionDefaultsResponse) => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const { signal } = controller;
    await Promise.all([
      API.getAgentModelOptions({ signal }), updated ?? API.getAgentSessionDefaults({ signal }),
    ]).then(([{ agents, provider_groups }, defaults]) => {
      if (!signal.aborted) {
        const label = createProviderLabel(provider_groups.map((group) => group.provider_name));
        const groups = provider_groups.map((group) => ({
          ...group, provider_name: label(group.provider_id, group.provider_name),
        }));
        setData({ agents, groups, defaults });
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
    const controller = new AbortController();
    API.listAgentCliStatuses({ signal: controller.signal }).then(({ engines }) => {
      if (!controller.signal.aborted) setStatuses(engines);
    }, () => { if (!controller.signal.aborted) setStatuses([]); });
    return () => controller.abort();
  }, []);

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

  async function afterChange() {
    await load();
    voidCall(useConfigStatusStore.getState().refresh());
  }

  async function saveDirect(req: CreateAgentRequest) {
    if (permissionSave) await permissionSave;
    const edit = dialog?.edit;
    if (edit) {
      await API.updateAgent(edit.id, {
        reasoning_effort: req.reasoning_effort, display_name: req.display_name, models: req.models, model: req.model ?? null,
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

  const { agents, groups, defaults } = data;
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
    <AgentSources selected={editor} groups={groups} statuses={statuses} onSelect={changeEditor}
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
      {error && !editor && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {agents.length > 0 && <SessionDefaults {...data} savingPermission={permissionSave !== null} busy={busy} save={save} />}
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-xl font-semibold tracking-tight">
          {t("settings_arcreel_agent")}{" "}
          {agents.length > 0 && <span className="text-sm font-normal text-muted-foreground">· {agents.length}</span>}
        </h2>
        <Button variant={agents.length ? "default" : "ghost"} disabled={busy}
          onClick={() => changeEditor(groups.length ? "provider" : "oauth")}><Plus aria-hidden />{t("add_credential")}</Button>
      </div>
      {agents.length === 0 ? (
        <AgentWelcome hasProviders={groups.length > 0} onSelect={changeEditor} />
      ) : (
        <div className="grid grid-cols-1 items-start gap-4 @2xl/page:grid-cols-2">{agents.map(renderCard)}</div>
      )}
      {(dialog || editor) && (
        <AddCredentialModal open={open} mode={editing || dialog?.edit ? "edit" : "create"} onClosed={resetEditor} {...modalProps}>
          {editor && (editing || (editor === "provider" && groups.length > 0) ? (
            <ProviderTarget groups={groups} agent={editing} busy={busy} error={error} cancel={cancel}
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
  onSelect: (source: Source) => void;
  onConnect: (initial: CreateAgentRequest, preset?: AcpRegistryEntry) => void;
}

function AgentSources({ selected, groups, statuses, onSelect, onConnect }: SourceProps) {
  const { t } = useTranslation("dashboard");
  const prefix = useId();
  const options = oauthEngines.map((engine) => ({
    ...engine, status: statuses?.find((item) => item.engine_kind === engine.kind),
  }));
  const ready = options.filter(({ status }) => status?.installed).length;
  const sources = [
    { id: "provider", icon: Bot, title: t("agent_provider_group"), description: t("agent_provider_hint"),
      meta: groups.length ? t("agent_provider_totals", { providers: groups.length, models: groups.reduce((n, g) => n + g.models.length, 0) })
        : t("agent_provider_empty") },
    { id: "oauth", icon: UserCheck, title: t("agent_auth_mode_subscription"), description: t("agent_oauth_hint"),
      meta: !statuses ? t("common:loading") : !statuses.length ? t("common:load_failed")
        : t("agent_harness_ready", { ready, total: options.length }) },
    { id: "local_acp", icon: Terminal, title: t("agent_auth_mode_local_acp"), description: t("agent_acp_hint"),
      meta: t("agent_acp_options") },
  ] as const;

  return (
    <>
      <div role="group" aria-label={t("agent_auth_mode_label")} className={sourceGrid}>
        {sources.map(({ id, icon: Icon, title, description, meta }) => (
          <button type="button" key={id} aria-label={title} aria-pressed={selected === id}
            aria-describedby={`${prefix}-${id}-desc ${prefix}-${id}-meta`}
            onClick={() => { if (selected !== id) onSelect(id); }}
            className={cn("sg-card-interactive surface-raised flex min-w-0 flex-col gap-2 p-4 text-left text-xs text-muted-foreground",
              selected === id ? "ring-2 ring-primary bg-primary/[0.04]" : "ring-1 ring-border/60")}>
            <Icon aria-hidden className="size-5 text-primary" />
            <span className="text-sm font-semibold text-foreground">{title}</span>
            <span id={`${prefix}-${id}-desc`} className="max-w-full truncate" title={description}>{description}</span>
            <span id={`${prefix}-${id}-meta`} className="mt-auto text-subtle-foreground tabular-nums">{meta}</span>
          </button>
        ))}
      </div>
      {selected === "oauth" && (
        <div className={cn("sg-settings-enter", sourceGrid)}>
          {options.map(({ kind, name, plan, status }) => (
            <article key={kind} aria-label={name}
              className="sg-card-interactive surface-raised flex min-w-0 flex-col gap-2 p-4 text-sm ring-1 ring-border/60">
              <h3 className="font-semibold">{name}</h3>
              <span className="text-xs text-muted-foreground">{plan}</span>
              {!statuses ? <span className="text-xs text-muted-foreground">{t("common:loading")}</span> : status?.installed
                ? <span className="truncate text-xs text-good" title={status.version ?? undefined}>
                    {t("agent_cli_installed")} {status.version?.match(/v?\d+(?:\.\d+)+/)?.[0] ?? status.version}
                  </span>
                : <Link className="text-xs text-primary hover:underline" href={settingsSectionPath("agent-harness")}>
                    {status ? t("agent_cli_not_installed") : t("agent_cli_section_title")} →
                  </Link>}
              <Button className="mt-auto" variant="outline" size="sm"
                onClick={() => onConnect({ engine_kind: kind, source_kind: "oauth" })}>
                {t("agent_connect_account")}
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

function defaultModel(agent: Agent) {
  return agent.model && agent.eligible_models.includes(agent.model) ? agent.model : agent.eligible_models[0];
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

function AgentWelcome({ hasProviders, onSelect }: { hasProviders: boolean; onSelect: SourceProps["onSelect"] }) {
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
          {harnesses.map(({ name, Icon }) => (
            <span key={name} role="img" aria-label={name} className="inline-flex items-center gap-2 rounded-full bg-muted px-3 py-1.5 text-sm">
              <Icon aria-hidden className="size-5" />{name}
            </span>
          ))}
        </div>
      </div>
      <div className="mx-auto grid w-full max-w-2xl grid-cols-1 gap-4 @xl/page:grid-cols-2">
        <div className={path}>
          <span className={tile}><KeyRound aria-hidden className="size-5" /></span>
          <h3 className="text-base font-semibold">{t("agent_start_provider_title")}</h3>
          <p className="mb-2 flex-1 text-sm leading-relaxed text-muted-foreground">{t("agent_start_setup")}</p>
          {hasProviders
            ? <Button className={cta} onClick={() => onSelect("provider")}>{t("agent_start_provider")}</Button>
            : <Link className={buttonVariants({ className: cta })} href={textProviders}>{t("agent_start_key")}</Link>}
        </div>
        <div className={path}>
          <span className={tile}><Terminal aria-hidden className="size-5" /></span>
          <h3 className="text-base font-semibold">{t("agent_start_direct_title")}</h3>
          <p className="mb-2 flex-1 text-sm leading-relaxed text-muted-foreground">{t("agent_start_account")}</p>
          <Button variant="outline" className={cta} onClick={() => onSelect("oauth")}>
            {t("agent_start_connect")}
          </Button>
        </div>
      </div>
    </>
  );
}

function agentHarness(agent: Agent) {
  if (agent.engine_kind === "acp" && agent.preset_id !== "antigravity") return;
  return harnesses.find(h => h.kind === agent.engine_kind);
}

function AgentIcon({ agent, className }: { agent: Agent; className: string }) {
  const Icon = agentHarness(agent)?.Icon ?? Terminal;
  return agent.provider_id ? <ProviderIcon providerId={agent.provider_id} className={className} />
    : <Icon aria-hidden className={className} />;
}

function modelName(group: AgentProviderGroup | undefined, model: string | null) {
  return group?.models.find(m => m.model_id === model)?.display_name || model;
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

function AgentCard({ agent, group, active, busy, onEdit, onPromote, onDelete }: {
  agent: Agent;
  group?: AgentProviderGroup;
  active: boolean;
  busy: boolean;
  onEdit: () => void;
  onPromote: () => void;
  onDelete: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const { health_status: health, reasoning_effort: effort } = agent;
  const provider = agent.source_kind === "provider";
  const local = agent.source_kind === "local_acp";
  const engine = agentHarness(agent)?.name ?? "ACP";
  const source = provider
    ? [group?.provider_name ?? agent.provider_display_name ?? t("providers"), engine,
        t("provider_model_count", { count: agent.eligible_models.length })].join(" · ")
    : local ? t("agent_local") : [engine, t("agent_subscription")].join(" · ");
  const details = local ? [agent.cli_path, ...(agent.cli_args ?? [])].join(" ")
    : [agent.account_label, agent.plan_tier].filter(Boolean).join(" · ");
  const model = provider ? defaultModel(agent) ?? agent.model : agent.model;
  const metadata = [
    modelName(group, model) || (provider ? "—" : t("agent_cli_default")),
    effort && `${t("agent_effort_short")} ${t(`pm_cap_reasoning_effort_${effort}`)}`,
  ].filter(Boolean).join(" · ");
  const status = health !== "ready" && (
    <span className="inline-flex items-center gap-1 text-xs text-destructive">
      <CircleAlert aria-hidden className="size-3.5 shrink-0" />{t(`agent_health_${health}`)}
    </span>
  );
  const { tray, send, dismiss, running } = useAgentTest(agent.id);
  const actions = (
    <div className="ml-auto flex flex-wrap items-center gap-1.5">
      {!running && health !== "ready" ? (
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
          <p className="truncate text-sm text-muted-foreground" title={[metadata, source, details].filter(Boolean).join("\n")}>{metadata}</p>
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

function ProviderTarget({ groups, agent, busy, save, error, cancel, children }: {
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
  const [model, setModel] = useState(agent?.model ?? "");
  const [engine, setEngine] = useState(agent?.engine_kind);
  const [subset, setSubset] = useState(agent?.models ?? null);
  const [preferred, setEffort] = useState(agent?.reasoning_effort ?? null);
  const group = provider ? groups.find(item => item.provider_id === provider) : groups[0];
  const providers = groups.map(item => ({ value: item.provider_id, label: item.provider_name }));
  if (agent?.provider_id && !groups.some(item => item.provider_id === agent.provider_id)) {
    providers.unshift({ value: agent.provider_id, label: agent.provider_display_name ?? t("providers") });
  }
  const kinds = [...new Set(group?.models.flatMap(m => m.engine_options.map(r => r.engine_kind)))];
  const kind = engine && kinds.includes(engine) ? engine : group?.models[0].default_engine_kind;
  const models = group?.models.filter(m => m.engine_options.some(r => r.engine_kind === kind)) ?? [];
  const choices = models.filter(m => !subset || subset.includes(m.model_id));
  const selected = choices.find(m => m.model_id === model)?.model_id;
  const providerChanged = provider !== agent?.provider_id;
  const subsetChanged = subset !== (agent?.models ?? null) &&
    (!subset || !agent?.models || subset.length !== agent.models.length || subset.some(id => !agent.models?.includes(id)));
  const routeChanged = providerChanged || engine !== agent?.engine_kind || model !== (agent?.model ?? "") || subsetChanged;
  const pin = agent?.wire_protocol;
  const supportsPin = (m: AgentProviderGroup["models"][number]) =>
    m.engine_options.some(r => r.engine_kind === kind && r.wire_protocol === pin);
  // A subset must be fully routable. In automatic mode the pin can filter the provider's models.
  const compatible = subset ? choices.every(supportsPin)
    : choices.some(m => (!selected || m.model_id === selected) && supportsPin(m));
  const routed = !providerChanged && pin && compatible ? choices.filter(supportsPin) : choices;
  const levels = (routed.find(m => m.model_id === selected) ?? routed[0])?.allowed_reasoning_efforts ?? DEFAULT_AGENT_REASONING_EFFORTS;
  const effort = selectedEffort(levels, preferred);
  const fields: CreateAgentRequest = {};
  if (!agent || name.trim() !== agent.display_name) fields.display_name = name.trim() || group?.provider_name;
  const effortChanged = preferred !== (agent?.reasoning_effort ?? null);
  if (!agent || ((routeChanged || effortChanged) && effort !== agent.reasoning_effort)) fields.reasoning_effort = effort;
  if (group && (!agent || routeChanged)) {
    if (!agent || providerChanged) fields.provider_id = group.provider_id;
    if (!agent || kind !== agent.engine_kind) fields.engine_kind = kind;
    if (!agent || (selected ?? null) !== agent.model) fields.model = selected ?? null;
    if (!agent || subsetChanged) fields.models = subset ? choices.map(m => m.model_id) : null;
    if (!agent || providerChanged || (pin && !compatible)) fields.wire_protocol = null;
  }
  const apply = () => save(fields);
  const dirty = agent ? Object.keys(fields).length > 0 : !!name || routeChanged || !!preferred;
  const renameOnly = agent && !routeChanged && !effortChanged;
  const canSave = renameOnly ? dirty && !!name.trim() : choices.length > 0;
  useLeaveGuard({ scope: "agent-target", dirty, saving: busy, save: canSave ? apply : null });
  const link = !group ? textProviders : providerSettingsPath(group.credential_type === "custom"
    ? { custom: group.credential_id, model: selected } : { preset: group.provider_id, model: selected });

  return (
    <>
      <DialogBody>
        <div className="flex min-w-0 flex-col gap-4">
          {children}
          <label className="text-sm font-medium">{t("display_name")}
            <Input value={name} placeholder={group?.provider_name ?? agent?.display_name} onChange={e => setName(e.target.value)} />
          </label>
          <AgentChoice label={t("providers")} value={provider ?? group?.provider_id ?? ""} disabled={busy || providers.length === 1}
            items={providers}
            onChange={id => { setProvider(id); setModel(""); setEngine(undefined); setSubset(null); }} />
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
            <span className="text-muted-foreground wrap-anywhere">
              {group ? [group.plan_label, group.credential_label, t("agent_billing_mode_" + group.billing_mode)].filter(Boolean).join(" · ")
                : agent && t(`agent_health_${agent.health_status}`)}
            </span>
            <Link className="text-primary underline underline-offset-4" href={link}>{t("agent_manage_provider")}</Link>
          </div>
          {group && kind && <>
            <AgentChoice label={t("agent_engine_override_label")} value={kind} items={kinds.map(value => ({
              value, label: value === "acp" ? "Antigravity / ACP" : harnesses.find(h => h.kind === value)?.name ?? value,
            }))}
              onChange={id => { setEngine(id); setSubset(null); setModel(""); }} />
            <div className="flex flex-wrap gap-2">
              <Button size="sm" variant={subset ? "outline" : "secondary"} aria-pressed={!subset}
                onClick={() => setSubset(null)}>{t("agent_all_models")}</Button>
              {models.map(({ model_id: id, display_name }) => {
                const included = !!subset?.includes(id);
                return <Button key={id} size="sm" variant={included ? "secondary" : "outline"} aria-pressed={included}
                  onClick={() => {
                    const next = included ? subset?.filter(m => m !== id) : [...(subset ?? []), id];
                    setSubset(next?.length ? next : null);
                    if (!next?.includes(model)) setModel("");
                  }}>{display_name || id}</Button>;
              })}
            </div>
            <AgentChoice label={t("default_model")} value={selected ?? ""} disabled={busy}
              items={[{ value: "", label: t("agent_first_model") }, ...choices.map(item => ({ value: item.model_id, label: item.display_name || item.model_id }))]}
              onChange={setModel} />
            {effort && <AgentChoice label={t("agent_reasoning_effort_label")} value={effort}
              items={levels.map(value => ({ value, label: t(`pm_cap_reasoning_effort_${value}`) }))}
              onChange={id => setEffort(levels.find(value => value === id) ?? effort)} />}
          </>}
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

function DefaultModelPicker({ defaults, agents, groups, busy, save }: DefaultProps) {
  const { t } = useTranslation("dashboard");
  const [open, setOpen] = useState(false);
  const ready = agents.filter(agent => agent.health_status === "ready");
  const selected = ready.find(agent => agent.id === defaults.agent_id);
  const groupFor = (agent: Agent) => groups.find(group => group.provider_id === agent.provider_id);
  const modelLabel = selected
    ? [selected.display_name, modelName(groupFor(selected), defaults.model) || t("agent_cli_default")].join(" · ")
    : t("select_model_placeholder");
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger disabled={busy || !ready.length} title={modelLabel} aria-label={`${t("default_model")} · ${modelLabel}`}
        render={<Button variant="outline" className="min-w-0 max-w-full shrink rounded-full" />}>
        {selected && <AgentIcon agent={selected} className="size-4 shrink-0" />}
        <span className="truncate">{modelLabel}</span><ChevronDown aria-hidden />
      </PopoverTrigger>
      <PopoverContent align="end" aria-label={t("default_model")}>
        {ready.map(agent => {
          const choices = new Set<string | null>(agent.eligible_models);
          if (!agent.provider_id) choices.add(agent.model);
          const group = groupFor(agent);
          return (
            <div key={agent.id} role="group" aria-label={agent.display_name}>
              <div className="flex items-center gap-2 px-2 py-1 text-xs font-medium text-muted-foreground">
                <AgentIcon agent={agent} className="size-4 shrink-0" />
                <span className="truncate" title={agent.display_name}>{agent.display_name}</span>
              </div>
              {[...choices].map(model => {
                const label = modelName(group, model) || t("agent_cli_default");
                const active = agent.id === selected?.id && model === defaults.model;
                return (
                  <Button key={model ?? ""} variant="ghost" className="w-full justify-between" title={model ?? label}
                    aria-pressed={active} disabled={busy} onClick={() => {
                      setOpen(false);
                      void save({ agent_id: agent.id, model });
                    }}>
                    <span className="truncate">{label}</span>{active && <Check aria-hidden className="text-primary" />}
                  </Button>
                );
              })}
            </div>
          );
        })}
      </PopoverContent>
    </Popover>
  );
}

function SessionDefaults(props: DefaultProps & { savingPermission: boolean }) {
  const { t } = useTranslation("dashboard");
  const { defaults, busy, save } = props;
  const current = defaults.permission_mode;
  const caps = defaults.capabilities;
  const efforts = defaults.reasoning_efforts_known ? defaults.allowed_reasoning_efforts : DEFAULT_AGENT_REASONING_EFFORTS;
  const row = "flex flex-col gap-3 p-4 @3xl/page:flex-row @3xl/page:items-center @3xl/page:justify-between";
  const currentEffort = defaults.agent_id === null ? null
    : (defaults.reasoning_effort ?? selectedEffort(efforts, null));
  const effortLabel = (effort: NonNullable<typeof defaults.reasoning_effort>) => t(`pm_cap_reasoning_effort_${effort}`);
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
            <DefaultModelPicker {...props} />
            {currentEffort && (
              <DropdownMenu>
                <DropdownMenuTrigger disabled={busy || defaults.agent_id === null}
                  aria-label={`${t("agent_reasoning_effort_label")} · ${effortLabel(currentEffort)}`}
                  render={<Button variant="outline" className="min-w-0 shrink rounded-full" />}>
                  <Gauge aria-hidden /><span className="truncate">{effortLabel(currentEffort)}</span><ChevronDown aria-hidden />
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuRadioGroup value={currentEffort}
                    onValueChange={value => {
                      const level = efforts.find(e => e === value);
                      if (level) void save({ reasoning_effort: level });
                    }}>
                    {efforts.map(effort => (
                      <DropdownMenuRadioItem key={effort} value={effort} closeOnClick>
                        {effortLabel(effort)}
                      </DropdownMenuRadioItem>
                    ))}
                  </DropdownMenuRadioGroup>
                </DropdownMenuContent>
              </DropdownMenu>
            )}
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
