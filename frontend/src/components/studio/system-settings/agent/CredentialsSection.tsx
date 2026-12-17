import { useCallback, useEffect, useId, useRef, useState } from "react";
import { Bot, Star, Loader2, Pencil, Play, Plus, Terminal, Trash2, UserCheck } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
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
import { Button } from "@/components/ui/button";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { useConfigStatusStore, useSectionConfigIssues } from "@/stores/config-status-store";
import { ALL_PERMISSION_MODES, type CliEngineStatus, type AgentSessionConfigPatch, type AgentSessionDefaultsResponse } from "@/types";
import type {
  AcpRegistryEntry, AgentConnection, AgentProviderGroup, CreateAgentConnectionRequest, TestConnectionResponse,
} from "@/types/agent/agent-connection";
import { ALL_REASONING_EFFORTS } from "@/types/system/system";
import { errMsg, voidCall } from "@/utils/async";
import { createProviderLabel } from "@/utils/providers/provider-models";

import { ACP_CUSTOM_PRESET_ID, AcpPresetPicker, useAcpRegistry } from "./AcpLocalCommandEditor";
import { AddCredentialModal } from "./AddCredentialModal";
import { AgentChoice } from "./AgentChoice";
import { TestResultPanel } from "./TestResultPanel";

interface Sources {
  direct: AgentConnection[];
  favorites: string[];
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
  const [editor, setEditor] = useState<Source | AgentProviderGroup | null>(null);
  const [statuses, setStatuses] = useState<CliEngineStatus[] | null>(null);
  const [testGroup, setTestGroup] = useState<AgentProviderGroup | null>(null);
  const [testMessage, setTestMessage] = useState<{ id: string; message: string; success: boolean } | null>(null);
  const [dialog, setDialog] = useState<{ edit?: AgentConnection; registry?: AcpRegistryEntry[]; initial: CreateAgentConnectionRequest } | null>(null);
  const [remove, setRemove] = useState<AgentConnection | null>(null);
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
      API.listAgentConnections({ signal }), API.getAgentModelOptions({ signal }), API.getAgentSessionDefaults({ signal }),
    ]).then(([{ connections }, { provider_groups, favorites = [] }, defaults]) => {
      if (!signal.aborted) {
        const label = createProviderLabel(provider_groups.map((group) => group.provider_name));
        const groups = provider_groups.map((group) => ({
          ...group, provider_name: label(group.provider_id, group.provider_name),
        }));
        setData({ direct: connections, groups, favorites, defaults });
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

  async function saveDirect(req: CreateAgentConnectionRequest) {
    const edit = dialog?.edit;
    if (edit) {
      await API.updateAgentConnection(edit.id, {
        display_name: req.display_name, models: req.models, model: req.model ?? null,
        cli_path: req.cli_path, cli_args: req.cli_args,
        account_ref: req.account_ref, account_label: req.account_label, plan_tier: req.plan_tier,
      });
    } else {
      await API.createAgentConnection(req);
    }
    await afterChange();
  }

  if (!data) return error ? (
    <div role="alert">{error} <Button variant="outline" onClick={() => void load()}>{t("common:retry")}</Button></div>
  ) : <Loader2 aria-label={t("common:loading")} className="size-4 animate-spin" />;

  const { direct, groups, defaults } = data;
  async function save(patch: AgentSessionConfigPatch) {
    return run(async () => {
      const updated = await API.updateAgentSessionDefaults(patch);
      setData((old) => old && { ...old, defaults: updated });
      if (patch.provider_id) setEditor(null);
      voidCall(useConfigStatusStore.getState().refresh());
    });
  }

  const changeEditor = (next: typeof editor) => confirmLeave(() => {
    setEditor(next);
    setError("");
  }, { scope: "agent-target" });

  const toggleFavorite = (key: string) => run(async () => {
    const favorites = data.favorites.includes(key)
      ? data.favorites.filter((item) => item !== key) : [...data.favorites, key];
    const updated = await API.updateAgentModelFavorites(favorites);
    setData((old) => old && { ...old, favorites: updated.favorites });
  });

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
  const candidates = editing ? [editing] : groups;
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
      {(editor === "provider" || editing) && (candidates.length
        ? <ProviderTarget groups={candidates} defaults={defaults} save={save} busy={busy}
            favorites={data.favorites} toggleFavorite={toggleFavorite} />
        : <p className="sg-settings-enter surface-raised p-4 text-sm ring-1 ring-border/60">{t("agent_no_compatible")}{" "}
            <Link className="text-primary underline" href={settingsSectionPath("providers", { cap: "text" })}>{t("provider_enable")} →</Link>
          </p>)}
      {!editor && <>
        {!direct.length && !groups.length && <p className="text-sm text-muted-foreground">{t("agent_group_empty")}</p>}
        {direct.map((item) => {
          const active = defaults.connection_id === item.id && !defaults.provider_id;
          const local = item.auth_mode === "local_acp";
          const account = [item.account_label, item.plan_tier].filter(Boolean).join(" · ");
          return (
            <AgentCard key={item.id} title={item.display_name} active={active}
              source={local ? t("agent_local") : t("agent_subscription")}
              status={local
                ? <span className="text-xs text-muted-foreground" translate="no">ACP · {[item.cli_path, ...(item.cli_args ?? [])].join(" ")}</span>
                : <>{harness(item.engine_kind)}{account && <span className="text-xs">{account}</span>}</>}
              model={item.model} models={item.models ?? []}
              actions={<>
                {(!active || defaults.model !== item.model) && <Button size="sm" variant="outline" disabled={busy}
                  onClick={() => void run(async () => { await API.activateAgentConnection(item.id); await afterChange(); })}>
                  {t("agent_set_default")}
                </Button>}
                <Button size="sm" variant="ghost" disabled={busy} onClick={() => void run(async () => {
                  setResult(null);
                  setResult({ id: item.id, response: await API.testAgentConnection(item.id) });
                })}><Play aria-hidden />{t("cred_test_label")}</Button>
                <Button variant="ghost" size="icon-sm" disabled={busy} aria-label={t("cred_edit_label")}
                  onClick={() => setDialog({ edit: item, initial: item })}><Pencil aria-hidden /></Button>
                <Button variant="ghost" size="icon-sm" disabled={busy} aria-label={t("cred_delete_label")}
                  onClick={() => setRemove(item)}><Trash2 aria-hidden /></Button>
              </>}>
              {result?.id === item.id && <TestResultPanel result={result.response} />}
            </AgentCard>
          );
        })}
        {groups.map((group) => {
          const active = defaults.provider_id === group.provider_id;
          const model = defaultModel(group, defaults);
          return (
            <AgentCard key={group.provider_id} title={group.provider_name} active={active}
              source={t("providers")} model={model.model_id} models={group.models.map((m) => m.model_id)}
              status={harness((active && defaults.engine_kind) || model.default_engine_kind)}
              actions={<>
                {!active && <Button size="sm" variant="outline" disabled={busy} onClick={() => void save({
                  source_kind: "provider", provider_id: group.provider_id, model: model.model_id,
                  engine_kind: model.default_engine_kind, wire_protocol: model.default_wire_protocol, reasoning_effort: null,
                })}>{t("agent_set_default")}</Button>}
                <Button size="sm" variant="ghost" disabled={busy} onClick={() => setTestGroup(group)}>
                  <Play aria-hidden />{t("cred_test_label")}
                </Button>
                <Button variant="ghost" size="icon-sm" disabled={busy} aria-label={t("cred_edit_label")}
                  onClick={() => changeEditor(group)}><Pencil aria-hidden /></Button>
              </>}>
              {testMessage?.id === group.provider_id && <p role="status" className={testMessage.success ? "text-sm text-good" : "text-sm text-destructive"}>{testMessage.message}</p>}
            </AgentCard>
          );
        })}
        <SessionDefaults data={data} busy={busy} save={save} />
      </>}
      <AlertDialog open={!!testGroup} onOpenChange={(open) => { if (!open) setTestGroup(null); }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("pm_test_confirm_title")}</AlertDialogTitle>
            <AlertDialogDescription>
              {testGroup && defaultModel(testGroup, defaults).model_id} · {t("pm_test_confirm_billing_note")}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("common:cancel")}</AlertDialogCancel>
            <AlertDialogAction onClick={() => void run(async () => {
              if (!testGroup) return;
              const id = testGroup.provider_id;
              const model = defaultModel(testGroup, defaults);
              setTestMessage(null);
              const response = await API.testTextModel({ backend: id + "/" + model.model_id });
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
              await API.deleteAgentConnection(remove.id);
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
  onConnect: (initial: CreateAgentConnectionRequest, registry?: AcpRegistryEntry[]) => void;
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
                onClick={() => onConnect({ engine_kind: kind, auth_mode: "oauth" })}>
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
        engine_kind: "acp", auth_mode: "local_acp", preset_id: entry?.entry_id ?? ACP_CUSTOM_PRESET_ID,
        display_name: entry?.display_name, cli_path: entry?.command, cli_args: entry?.args,
      }, registry.loadingRegistry ? undefined : registry.entries)} />
    </div>
  );
}

type SaveDefaults = (patch: AgentSessionConfigPatch) => Promise<boolean>;

function defaultModel(group: AgentProviderGroup, defaults: AgentSessionDefaultsResponse) {
  return group.models.find((m) => group.provider_id === defaults.provider_id && m.model_id === defaults.model) ?? group.models[0];
}

function AgentCard({ title, active, source, model, models, status, actions, children }: {
  title: string;
  active: boolean;
  source: string;
  model: string | null;
  models: string[];
  status: React.ReactNode;
  actions: React.ReactNode;
  children: React.ReactNode;
}) {
  const { t } = useTranslation("dashboard");
  const count = models.filter((id) => id !== model).length;
  return (
    <article aria-label={title} className="surface-raised flex flex-col gap-3 p-4 ring-1 ring-border/60">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-2 wrap-anywhere">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-base font-medium">{title}</h3>
            {active && <Badge>{t("agent_is_default")}</Badge>}
            <Badge variant="outline">{source}</Badge>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
            {status}
            <span translate="no">{model || t("agent_cli_default")}</span>
            {count > 0 && <span title={models.join(", ")}>{t("agent_model_more", { count })}</span>}
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-1">{actions}</div>
      </div>
      {children}
    </article>
  );
}

function ProviderTarget({ groups, defaults, busy, save, favorites, toggleFavorite }: {
  groups: AgentProviderGroup[];
  defaults: AgentSessionDefaultsResponse;
  busy: boolean;
  save: SaveDefaults;
  favorites: string[];
  toggleFavorite: (key: string) => Promise<boolean>;
}) {
  const { t } = useTranslation("dashboard");
  const [provider, setProvider] = useState(defaults.provider_id);
  const [modelId, setModelId] = useState<string | null>(null);
  const [routeId, setRouteId] = useState("");
  const group = groups.find((item) => item.provider_id === provider) ?? groups[0];
  const model = group.models.find((item) => item.model_id === modelId) ?? defaultModel(group, defaults);
  const routes = model.engine_options.map((item) => ({
    ...item, value: item.engine_kind + ":" + item.wire_protocol,
    label: (engines[item.engine_kind] ?? item.engine_kind) + " · " + t("agent_protocol_" + item.wire_protocol),
  }));
  const current = group.provider_id === defaults.provider_id && model.model_id === defaults.model;
  const route = routes.find((item) => item.value === routeId)
    ?? routes.find((item) => current && item.engine_kind === defaults.engine_kind && item.wire_protocol === defaults.wire_protocol)
    ?? routes.find((item) => item.engine_kind === model.default_engine_kind && item.wire_protocol === model.default_wire_protocol)
    ?? routes[0];
  const isDefault = current && route.engine_kind === defaults.engine_kind && route.wire_protocol === defaults.wire_protocol;
  const apply = () => save({
    source_kind: "provider", provider_id: group.provider_id, model: model.model_id, engine_kind: route.engine_kind,
    wire_protocol: route.wire_protocol, reasoning_effort: isDefault ? defaults.reasoning_effort : null,
  });
  useLeaveGuard({ scope: "agent-target", dirty: !isDefault && !!(modelId || routeId || provider !== defaults.provider_id), saving: busy, save: apply });
  const link = providerSettingsPath(group.credential_type === "custom"
    ? { custom: group.credential_id, model: model.model_id } : { preset: group.provider_id, model: model.model_id });

  return (
    <div className="sg-settings-enter surface-raised flex min-w-0 flex-col gap-4 p-4 ring-1 ring-border/60">
      <AgentChoice label={t("providers")} value={group.provider_id} disabled={busy || groups.length === 1}
        items={groups.map((item) => ({ value: item.provider_id, label: item.provider_name }))}
        onChange={(id) => { setProvider(id); setModelId(null); setRouteId(""); }} />
      <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
        <span className="text-muted-foreground wrap-anywhere">
          {[group.plan_label, group.credential_label, t("agent_billing_mode_" + group.billing_mode)].filter(Boolean).join(" · ")}
        </span>
        <Link className="text-primary underline underline-offset-4" href={link}>{t("agent_manage_provider")}</Link>
      </div>
      <p className="text-sm text-muted-foreground">{t("agent_all_models")}</p>
      <div className="flex flex-wrap gap-2">
        {group.models.map((item) => {
          const key = "provider:" + group.provider_id + ":" + item.model_id;
          const starred = favorites.includes(key);
          const name = item.display_name || item.model_id;
          return <Button key={key} disabled={busy} size="sm" variant={starred ? "secondary" : "outline"}
            aria-pressed={starred} aria-label={t(starred ? "agent_picker_unfavorite" : "agent_picker_favorite", { name })}
            onClick={() => void toggleFavorite(key)}>
            <Star aria-hidden className={starred ? "fill-current text-warn" : undefined} />{name}
          </Button>;
        })}
      </div>
      <AgentChoice label={t("default_model")} value={model.model_id} disabled={busy}
        items={group.models.map((item) => ({ value: item.model_id, label: item.display_name || item.model_id }))}
        onChange={(id) => { setModelId(id); setRouteId(""); }} />
      <details className="text-sm">
        <summary className="mb-2 cursor-pointer">{t("arcreel_agent_advanced")} · {route.label}</summary>
        <AgentChoice label={"Harness · " + t("agent_wire_protocol_label")} value={route.value}
          items={routes} disabled={busy || routes.length === 1} onChange={setRouteId} />
      </details>
      <div className="flex flex-wrap items-center gap-2">
        <Button disabled={busy || isDefault} onClick={() => void apply()}>{t("agent_set_default")}</Button>
        <p className="text-xs text-muted-foreground">{t("agent_defaults_hint")}</p>
      </div>
    </div>
  );
}

function SessionDefaults({ data, busy, save }: { data: Sources; busy: boolean; save: SaveDefaults }) {
  const { t } = useTranslation("dashboard");
  const { defaults } = data;
  const source = defaults.provider_id ? data.groups.find((item) => item.provider_id === defaults.provider_id)?.provider_name
    : data.direct.find((item) => item.id === defaults.connection_id)?.display_name;
  const current = defaults.permission_mode;
  const caps = defaults.capabilities;
  const efforts = defaults.reasoning_efforts_known ? defaults.allowed_reasoning_efforts : ALL_REASONING_EFFORTS;
  return (
    <section className="surface-raised flex min-w-0 flex-col gap-3 p-4 ring-1 ring-border/60">
      <h3 className="text-base font-medium">{t("agent_default_session_settings")}</h3>
      {source && (
        <>
          <p className="text-sm wrap-anywhere">{[source, defaults.model].filter(Boolean).join(" · ")}</p>
          {defaults.hide_reasoning_effort ? <p className="text-sm text-muted-foreground">{t("agent_reasoning_effort_hidden")}</p>
            : <div className="sm:max-w-xs"><AgentChoice label={t("agent_reasoning_effort_label")} value={defaults.reasoning_effort ?? "default"}
                disabled={busy || !efforts.length}
                items={[{ value: "default", label: t("agent_reasoning_effort_engine") },
                  ...efforts.map((value) => ({ value, label: t(`pm_cap_reasoning_effort_${value}`) }))]}
                onChange={(value) => void save({ reasoning_effort: efforts.find((effort) => effort === value) ?? null })} /></div>}
          {!defaults.hide_reasoning_effort && !defaults.reasoning_efforts_known &&
            <p className="text-xs text-muted-foreground">{t("agent_reasoning_effort_unknown")}</p>}
        </>
      )}
      <div className="relative min-w-0 overflow-x-auto py-1">
        <SegmentedControl
          label={t("agent_permission_title")}
          value={current}
          options={ALL_PERMISSION_MODES.map((mode) => ({
            value: mode,
            label: t(`agent_permission_mode_${mode.replaceAll("-", "_")}`),
            disabled: busy || (!!caps && (!caps.supported_permission_modes.includes(mode) ||
              (mode === "approval-required" && !caps.enforces_approval_required))),
          }))}
          onChange={(mode) => { if (mode !== current) void save({ permission_mode: mode }); }}
        />
      </div>
      <p className="text-sm text-muted-foreground">
        {defaults.permission_fallback_reason && t("agent_permission_fallback")}{" "}
        {current === "auto" && caps?.native_auto ? t("agent_auto_native") : t(`agent_permission_desc_${current.replaceAll("-", "_")}`)}
      </p>
    </section>
  );
}
