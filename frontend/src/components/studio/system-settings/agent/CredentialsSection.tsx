import { useCallback, useEffect, useId, useRef, useState } from "react";
import { Bot, Copy, Loader2, Pencil, Play, Plus, Terminal, Trash2, UserCheck } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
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
import { ALL_PERMISSION_MODES, type CliEngineStatus, type PermissionMode, type AgentSessionDefaultsResponse } from "@/types";
import type {
  AcpRegistryEntry, Agent, AgentProviderGroup, CreateAgentRequest, TestConnectionResponse,
} from "@/types/agent/agent-connection";
import { ALL_REASONING_EFFORTS } from "@/types/system/system";
import { errMsg, voidCall } from "@/utils/async";
import { createProviderLabel } from "@/utils/providers/provider-models";

import { ACP_CUSTOM_PRESET_ID, AcpPresetPicker, useAcpRegistry } from "./AcpLocalCommandEditor";
import { AddCredentialModal } from "./AddCredentialModal";
import { AgentChoice } from "./AgentChoice";
import { TestResultPanel } from "./TestResultPanel";

interface Sources {
  agents: Agent[];
  groups: AgentProviderGroup[];
  defaults: AgentSessionDefaultsResponse;
}

const engines: Record<string, string> = { claude_code: "Claude Code", codex: "Codex", pi: "Pi", acp: "Antigravity / ACP" };
type Source = "provider" | "oauth" | "local_acp";
const oauthEngines = [
  { kind: "claude_code", name: "Claude Code", plan: "Claude Pro / Max" },
  { kind: "codex", name: "Codex", plan: "ChatGPT Plus / Pro" },
  { kind: "acp", name: "Antigravity", plan: "Google Antigravity" },
];
const sourceGrid = "grid grid-cols-1 gap-3 @xl/page:grid-cols-3";

export function CredentialsSection() {
  const { t } = useTranslation("dashboard");
  const issues = useSectionConfigIssues("arcreel-agent");
  const [data, setData] = useState<Sources | null>(null);
  const [editor, setEditor] = useState<Source | Agent | null>(null);
  const [statuses, setStatuses] = useState<CliEngineStatus[] | null>(null);
  const [testAgent, setTestAgent] = useState<Agent | null>(null);
  const [testMessage, setTestMessage] = useState<{ id: number; message: string; success: boolean } | null>(null);
  const [dialog, setDialog] = useState<{ edit?: Agent; registry?: AcpRegistryEntry[]; initial: CreateAgentRequest } | null>(null);
  const [remove, setRemove] = useState<Agent | null>(null);
  const [result, setResult] = useState<{ id: number; response: TestConnectionResponse } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const confirmLeave = useConfirmLeave();
  const request = useRef<AbortController | null>(null);
  const load = useCallback(async () => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const { signal } = controller;
    await Promise.all([
      API.getAgentModelOptions({ signal }), API.getAgentSessionDefaults({ signal }),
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

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await action();
      return true;
    } catch (err) {
      setError(errMsg(err));
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function afterChange() {
    setEditor(null);
    setResult(null);
    await load();
    voidCall(useConfigStatusStore.getState().refresh());
  }

  async function saveDirect(req: CreateAgentRequest) {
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
  ) : <Loader2 aria-label={t("common:loading")} className="size-4 animate-spin" />;

  const { agents, groups } = data;
  async function save(mode: PermissionMode) {
    return run(async () => {
      const updated = await API.updateAgentSessionDefaults({ permission_mode: mode });
      setData(old => old && { ...old, defaults: updated });
      voidCall(useConfigStatusStore.getState().refresh());
    });
  }

  const changeEditor = (next: typeof editor) => confirmLeave(() => {
    setEditor(next);
    setError("");
  }, { scope: "agent-target" });

  function harness(kind: string) {
    const status = statuses?.find((item) => item.engine_kind === kind);
    return (
      <Link href={settingsSectionPath("agent-harness")}
        className="inline-flex items-center gap-1.5 rounded-full bg-muted px-2 py-1 text-xs hover:text-primary">
        {engines[kind] ?? kind}
        {status && <> · {status.installed ? t("agent_cli_installed") : t("agent_install_link")}</>}
      </Link>
    );
  }

  const editing = typeof editor === "object" ? editor : null;

  return (
    <section className="flex flex-col gap-5">
      <ConfigIssueNotice issues={issues} />
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-xl font-semibold tracking-tight">
          {t(editing ? "edit_credential_title" : editor ? "add_credential" : "settings_arcreel_agent")}
        </h2>
        {editor ? <Button key="cancel-add-agent" variant="ghost" disabled={busy} onClick={() => changeEditor(null)}>{t("common:cancel")}</Button>
          : <Button key="add-agent" disabled={busy} onClick={() => changeEditor(groups.length ? "provider" : "oauth")}><Plus aria-hidden />{t("add_credential")}</Button>}
      </div>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {typeof editor === "string" && (
        <AgentSources selected={editor} groups={groups} statuses={statuses} onSelect={changeEditor}
          onConnect={(initial, registry) => setDialog({ initial, registry })} />
      )}
      {(editor === "provider" || editing) && (groups.length || editing
        ? <ProviderTarget groups={groups} agent={editing} busy={busy} save={req => run(async () => {
            if (editing) await API.updateAgent(editing.id, req);
            else await API.createAgent({ ...req, source_kind: "provider" });
            await afterChange();
          })} />
        : <p className="sg-settings-enter surface-raised p-4 text-sm ring-1 ring-border/60">{t("agent_no_compatible")}{" "}
            <Link className="text-primary underline" href={textProviders}>{t("provider_enable")} →</Link>
          </p>)}
      {!editor && (!agents.length ? (
        <div className="surface-raised grid grid-cols-1 gap-3 p-5 ring-1 ring-border/60 @xl/page:grid-cols-2">
          <div className="flex flex-col items-start gap-2">
            <p className="flex-1 text-sm text-muted-foreground">{t(groups.length ? "agent_provider_hint" : "agent_start_setup")}</p>
            {groups.length
              ? <Button onClick={() => changeEditor("provider")}><Bot aria-hidden />{t("agent_start_key")}</Button>
              : <Link className={buttonVariants()} href={textProviders}><Bot aria-hidden />{t("agent_start_key")}</Link>}
          </div>
          <div className="flex flex-col items-start gap-2">
            <p className="flex-1 text-sm text-muted-foreground">{t("agent_start_account")}</p>
            <Button variant="outline" className="h-auto max-w-full whitespace-normal" onClick={() => changeEditor("oauth")}><UserCheck aria-hidden />{t("agent_start_connect")}</Button>
          </div>
        </div>
      ) : (
        <>
          <SessionDefaults defaults={data.defaults} busy={busy} save={save} />
          <div className="surface-raised divide-y divide-border/60 overflow-hidden ring-1 ring-border/60">
            {agents.map((item) => {
              const local = item.source_kind === "local_acp";
              const provider = item.source_kind === "provider";
              const ready = item.health_status === "ready";
              const metadata = local ? [item.cli_path, ...(item.cli_args ?? [])].join(" ")
                : [item.account_label, item.plan_tier].filter(Boolean).join(" · ");
              return (
                <AgentCard key={item.id} title={item.display_name} active={item.is_default}
                  source={provider ? groups.find(g => g.provider_id === item.provider_id)?.provider_name ?? item.provider_display_name ?? t("providers")
                    : local ? t("agent_local") : t("agent_subscription")}
                  status={<>{harness(item.engine_kind)}
                    <Badge variant={ready ? "outline" : "destructive"}>{t(`agent_health_${item.health_status}`)}</Badge>
                    {metadata && <span translate="no" title={metadata} className="min-w-0 flex-1 truncate">{metadata}</span>}</>}
                  model={provider ? defaultModel(item) ?? "—" : item.model} models={item.eligible_models} effort={item.reasoning_effort}
                  actions={<>
                    {item.health_status !== "ready" ? (
                      <Link className={buttonVariants({ variant: "outline", size: "sm" })} href={repairPath(item)}>
                        {t(`agent_repair_${item.health_status}`)}
                      </Link>
                    ) : <>
                      {!item.is_default && <Button size="sm" variant="outline" disabled={busy}
                        onClick={() => void run(async () => { await API.setDefaultAgent(item.id); await afterChange(); })}>
                        {t("agent_set_default")}
                      </Button>}
                      <Button size="sm" variant="ghost" disabled={busy} onClick={() => provider ? setTestAgent(item) : void run(async () => {
                        setResult(null);
                        setResult({ id: item.id, response: await API.testAgent(item.id) });
                      })}><Play aria-hidden />{t("cred_test_label")}</Button>
                    </>}
                    <Button variant="ghost" size="icon-sm" disabled={busy} aria-label={t("cred_edit_label")}
                      onClick={() => provider ? changeEditor(item) : setDialog({ edit: item, initial: item })}><Pencil aria-hidden /></Button>
                    <Button variant="ghost" size="icon-sm" disabled={busy} aria-label={t("agent_clone")}
                      onClick={() => void run(async () => { await API.cloneAgent(item.id); await afterChange(); })}><Copy aria-hidden /></Button>
                    <Button variant="ghost" size="icon-sm" disabled={busy} aria-label={t("cred_delete_label")}
                      onClick={() => setRemove(item)}><Trash2 aria-hidden /></Button>
                  </>}>
                  {result?.id === item.id && <TestResultPanel result={result.response} />}
                  {testMessage?.id === item.id && <p role="status" className={testMessage.success ? "text-sm text-good" : "text-sm text-destructive"}>{testMessage.message}</p>}
                </AgentCard>
              );
            })}
          </div>
        </>
      ))}
      <AlertDialog open={!!testAgent} onOpenChange={(open) => { if (!open) setTestAgent(null); }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("pm_test_confirm_title")}</AlertDialogTitle>
            <AlertDialogDescription>
              {testAgent && defaultModel(testAgent)} · {t("pm_test_confirm_billing_note")}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("common:cancel")}</AlertDialogCancel>
            <AlertDialogAction onClick={() => void run(async () => {
              if (!testAgent) return;
              const id = testAgent.id;
              const model = defaultModel(testAgent);
              setTestMessage(null);
              const response = await API.testTextModel({ backend: testAgent.provider_id + "/" + model });
              setTestMessage({ id, message: response.message, success: response.success });
            })}>{t("pm_test_confirm_action")}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
      {dialog && <AddCredentialModal open mode={dialog.edit ? "edit" : "create"} initial={dialog.initial} registry={dialog.registry}
        onSubmit={saveDirect} onClose={() => setDialog(null)} />}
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
  onConnect: (initial: CreateAgentRequest, registry?: AcpRegistryEntry[]) => void;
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
  const registry = useAcpRegistry(true);
  return (
    <div className="sg-settings-enter surface-raised flex flex-col gap-3 p-4 ring-1 ring-border/60">
      <AcpPresetPicker {...registry} onSelect={(entry) => onConnect({
        engine_kind: "acp", source_kind: "local_acp", preset_id: entry?.entry_id ?? ACP_CUSTOM_PRESET_ID,
        display_name: entry?.display_name, cli_path: entry?.command, cli_args: entry?.args,
      }, registry.loadingRegistry ? undefined : registry.entries)} />
    </div>
  );
}

type SaveDefaults = (mode: PermissionMode) => Promise<boolean>;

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

function AgentCard({ title, active, source, model, models, effort, status, actions, children }: {
  title: string;
  active: boolean;
  source: string;
  model: string | null;
  models: string[];
  effort: Agent["reasoning_effort"];
  status: React.ReactNode;
  actions: React.ReactNode;
  children: React.ReactNode;
}) {
  const { t } = useTranslation("dashboard");
  const count = models.filter((id) => id !== model).length;
  return (
    <article aria-label={title} className="flex min-w-0 flex-col gap-3 px-4 py-3">
      <div className="flex flex-col gap-3 @2xl/page:flex-row @2xl/page:items-center">
        <div className="flex min-w-0 flex-1 flex-col gap-1 wrap-anywhere">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-base font-medium">{title}</h3>
            {active && <Badge>{t("agent_is_default")}</Badge>}
            <Badge variant="outline">{source}</Badge>
          </div>
          <div className="flex flex-wrap items-center gap-1.5 text-sm text-muted-foreground">
            {status}
            <div className="flex min-w-0 items-center gap-1.5">
              <span translate="no" className="min-w-0 truncate" title={model ?? undefined}>{model || t("agent_cli_default")}</span>
              {effort != null && <span className="shrink-0">{t("agent_effort_short")} {t(`pm_cap_reasoning_effort_${effort}`)}</span>}
              {count > 0 && <span className="shrink-0" title={models.join(", ")}>{t("agent_model_more", { count })}</span>}
            </div>
          </div>
        </div>
        <div className="flex shrink-0 flex-wrap items-center justify-end gap-1">{actions}</div>
      </div>
      {children}
    </article>
  );
}

function ProviderTarget({ groups, agent, busy, save }: {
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
  const [effort, setEffort] = useState(agent?.reasoning_effort ?? null);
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
  // A missing group has no valid route to re-submit. PATCH only the editable name.
  const apply = () => !group ? save({ display_name: name.trim() }) : save({
    display_name: name.trim() || group.provider_name, provider_id: group.provider_id, model: selected ?? null,
    models: subset ? choices.map(m => m.model_id) : null, engine_kind: kind,
    wire_protocol: group.provider_id === agent?.provider_id ? agent.wire_protocol : null, reasoning_effort: effort,
  });
  const dirty = name !== (agent?.display_name ?? "") || model !== (agent?.model ?? "") || engine !== agent?.engine_kind ||
    subset !== (agent?.models ?? null) || provider !== agent?.provider_id || effort !== (agent?.reasoning_effort ?? null);
  const canSave = group ? choices.length > 0 : !!name.trim();
  useLeaveGuard({ scope: "agent-target", dirty, saving: busy, save: canSave ? apply : null });
  const link = !group ? textProviders : providerSettingsPath(group.credential_type === "custom"
    ? { custom: group.credential_id, model: selected } : { preset: group.provider_id, model: selected });

  return (
    <div className="sg-settings-enter surface-raised flex min-w-0 flex-col gap-4 p-4 ring-1 ring-border/60">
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
        <AgentChoice label={t("agent_engine_override_label")} value={kind} items={kinds.map(value => ({ value, label: engines[value] ?? value }))}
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
        <AgentChoice label={t("agent_reasoning_effort_label")} value={effort ?? "default"}
          items={[{ value: "default", label: t("agent_reasoning_effort_engine") }, ...ALL_REASONING_EFFORTS.map(value => ({ value, label: t(`pm_cap_reasoning_effort_${value}`) }))]}
          onChange={id => setEffort(ALL_REASONING_EFFORTS.find(value => value === id) ?? null)} />
      </>}
      <div className="flex flex-wrap items-center gap-2">
        <Button disabled={busy || !canSave} onClick={() => void apply()}>{t(agent ? "common:save" : "common:add")}</Button>
        <p className="text-xs text-muted-foreground">{t("agent_defaults_hint")}</p>
      </div>
    </div>
  );
}

function SessionDefaults({ defaults, busy, save }: { defaults: AgentSessionDefaultsResponse; busy: boolean; save: SaveDefaults }) {
  const { t } = useTranslation("dashboard");
  const current = defaults.permission_mode;
  const caps = defaults.capabilities;
  return (
    <section className="surface-raised flex min-w-0 flex-col gap-2 p-4 ring-1 ring-border/60">
      <h3 className="text-base font-medium">{t("agent_default_session_permission")}</h3>
      <div className="min-w-0">
        <div className="relative min-w-0 overflow-x-auto py-1">
          <SegmentedControl
            label={t("agent_default_session_permission")}
            value={current}
            options={ALL_PERMISSION_MODES.map((mode) => ({
              value: mode,
              label: t(`agent_permission_mode_${mode.replaceAll("-", "_")}`),
              disabled: busy || (!!caps && (!caps.supported_permission_modes.includes(mode) ||
                (mode === "approval-required" && !caps.enforces_approval_required))),
            }))}
            onChange={(mode) => { if (mode !== current) void save(mode); }}
          />
        </div>
        <p className="text-xs text-muted-foreground">
          {defaults.permission_fallback_reason && t("agent_permission_fallback")}{" "}
          {current === "auto" && caps?.native_auto ? t("agent_auto_native") : t(`agent_permission_desc_${current.replaceAll("-", "_")}`)}
        </p>
      </div>
    </section>
  );
}
