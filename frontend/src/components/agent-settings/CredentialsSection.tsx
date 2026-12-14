import { useCallback, useEffect, useRef, useState } from "react";
import { Bot, Check, Loader2, Pencil, Play, Plus, Terminal, Trash2, UserCheck } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { Link } from "wouter";

import { API } from "@/api";
import { providerSettingsPath, settingsSectionPath } from "@/app-routes";
import { ConfigIssueNotice } from "@/components/pages/settings/ConfigIssueNotice";
import { useConfirmLeave, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { useConfigStatusStore, useSectionConfigIssues } from "@/stores/config-status-store";
import { ALL_PERMISSION_MODES, type AgentSessionConfigPatch, type AgentSessionDefaultsResponse } from "@/types";
import type {
  AgentConnection, AgentProviderGroup, CreateAgentConnectionRequest, TestConnectionResponse,
} from "@/types/agent/agent-connection";
import { ALL_REASONING_EFFORTS } from "@/types/system/system";
import { errMsg, voidCall } from "@/utils/async";
import { createProviderLabel } from "@/utils/providers/provider-models";

import { AddCredentialModal } from "./AddCredentialModal";
import { AgentChoice } from "./AgentChoice";
import { AgentCliSection } from "./AgentCliSection";
import { TestResultPanel } from "./TestResultPanel";

interface Sources {
  direct: AgentConnection[];
  groups: AgentProviderGroup[];
  defaults: AgentSessionDefaultsResponse;
}

const engines: Record<string, string> = { claude_code: "Claude Code", codex: "Codex", pi: "Pi", acp: "Antigravity / ACP" };
const directKey = (id: number) => `direct:${id}`;
const providerKey = (group: AgentProviderGroup) => `provider:${group.provider_id}`;

export function CredentialsSection() {
  const { t } = useTranslation("dashboard");
  const issues = useSectionConfigIssues("arcreel-agent");
  const [data, setData] = useState<Sources | null>(null);
  const [selection, setSelection] = useState<string | null>(null);
  const [creating, setCreating] = useState<string | null>(null);
  const [providerChosen, setProviderChosen] = useState(false);
  const [dialog, setDialog] = useState<{ edit?: AgentConnection; initial: CreateAgentConnectionRequest } | null>(null);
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
    ]).then(([{ connections }, { provider_groups }, defaults]) => {
      if (!signal.aborted) {
        const label = createProviderLabel(provider_groups.map((group) => group.provider_name));
        const groups = provider_groups.map((group) => ({
          ...group, provider_name: label(group.provider_id, group.provider_name),
        }));
        setData({ direct: connections, groups, defaults });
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

  function select(key: string | null) {
    setSelection(key);
    setCreating(null);
    setProviderChosen(false);
    setResult(null);
    setError("");
  }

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

  async function afterChange(key: string | null) {
    select(key);
    await load();
    voidCall(useConfigStatusStore.getState().refresh());
  }

  async function saveDirect(req: CreateAgentConnectionRequest) {
    const edit = dialog?.edit;
    const connection = edit
      ? await API.updateAgentConnection(edit.id, {
          display_name: req.display_name, model: req.model ?? null, cli_path: req.cli_path, cli_args: req.cli_args,
          account_ref: req.account_ref, account_label: req.account_label, plan_tier: req.plan_tier,
        })
      : await API.createAgentConnection(req);
    await afterChange(directKey(connection.id));
  }

  if (!data) return error ? (
    <div role="alert">{error} <Button variant="outline" onClick={() => void load()}>{t("common:retry")}</Button></div>
  ) : <Loader2 aria-label={t("common:loading")} className="size-4 animate-spin" />;

  const { direct, groups, defaults } = data;
  const current = defaults.provider_id ? `provider:${defaults.provider_id}`
    : defaults.connection_id != null ? directKey(defaults.connection_id) : null;
  const selected = creating ? null : selection ?? current ?? (direct[0] && directKey(direct[0].id));
  const connection = direct.find((row) => directKey(row.id) === selected);
  const group = groups.find((row) => providerKey(row) === selected);
  const compatible = groups.filter((item) => item.models.some((model) =>
    model.engine_options.some((route) => route.engine_kind === creating)));
  const editingProvider = creating && providerChosen ? compatible[0] : group;

  async function save(patch: AgentSessionConfigPatch) {
    return run(async () => {
      const updated = await API.updateAgentSessionDefaults(patch);
      setData((old) => old && { ...old, defaults: updated });
      if (patch.provider_id) select(`provider:${patch.provider_id}`);
      voidCall(useConfigStatusStore.getState().refresh());
    });
  }

  function entry(key: string, label: string, icon: typeof Bot) {
    const Icon = icon;
    return (
      <li key={key} aria-label={label} className="min-w-0">
        <button
          type="button" disabled={busy} aria-current={selected === key ? "true" : undefined}
          onClick={() => { if (key !== selected) confirmLeave(() => select(key), { scope: "agent-target" }); }}
          className={cn("flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring",
            selected === key ? "bg-primary/12 text-primary" : "hover:bg-muted")}
        >
          <Icon className="size-4 shrink-0" aria-hidden />
          <span title={label} className="min-w-0 flex-1 truncate">{label}</span>
          {current === key && <Check className="size-4 shrink-0" aria-label={t("agent_is_default")} />}
        </button>
      </li>
    );
  }

  return (
    <>
      {!creating && <ConfigIssueNotice issues={issues} />}
      <div className="grid min-w-0 gap-6 @3xl/page:grid-cols-[minmax(12rem,16rem)_minmax(0,1fr)]">
        <aside className="flex min-w-0 flex-col gap-4">
          {!creating && <Button disabled={busy} onClick={() => confirmLeave(() => {
            select(null);
            setCreating("claude_code");
          }, { scope: "agent-target" })}><Plus aria-hidden />{t("add_credential")}</Button>}
          <div>
            <h3 className="mb-1 text-sm font-medium text-muted-foreground">{t("agent_direct_group")}</h3>
            <ul className="flex flex-col gap-1">
              {direct.map((item) => entry(directKey(item.id), item.display_name, item.auth_mode === "oauth" ? UserCheck : Terminal))}
            </ul>
            {!direct.length && <p className="text-sm text-muted-foreground">{t("agent_group_empty")}</p>}
          </div>
          <div>
            <h3 className="mb-1 text-sm font-medium text-muted-foreground">{t("agent_provider_group")}</h3>
            <ul className="flex flex-col gap-1">
              {groups.map((item) => entry(providerKey(item), item.provider_name, Bot))}
            </ul>
            {!groups.length && <p className="text-sm text-muted-foreground">{t("agent_group_empty")}</p>}
          </div>
        </aside>
        <div className="flex min-w-0 flex-col gap-5">
          {creating && (
            <>
              <div className="flex items-center justify-between gap-2">
                <h2 className="text-lg font-medium">{t("add_credential")}</h2>
                <Button variant="ghost" onClick={() => confirmLeave(() => select(null), { scope: "agent-target" })}>{t("common:cancel")}</Button>
              </div>
              <AgentChoice label={t("agent_engine_override_label")} value={creating}
                items={Object.entries(engines).map(([value, label]) => ({ value, label }))}
                onChange={(kind) => confirmLeave(() => { setCreating(kind); setProviderChosen(false); }, { scope: "agent-target" })} />
              <AgentCliSection key={creating} engineKind={creating} />
              <div className="flex flex-col gap-2">
                <h3 className="text-sm font-medium">{t("agent_auth_mode_label")}</h3>
                <div className="flex flex-wrap gap-2">
                  {creating !== "pi" && <Button variant="outline" onClick={() => confirmLeave(() => {
                    setProviderChosen(false);
                    setDialog({ initial: { engine_kind: creating, auth_mode: "oauth" } });
                  }, { scope: "agent-target" })}>
                    <UserCheck aria-hidden />{t("agent_auth_mode_subscription")}
                  </Button>}
                  {creating === "acp" ? <Button variant="outline" onClick={() => setDialog({ initial: { engine_kind: "acp", auth_mode: "local_acp" } })}>
                    <Terminal aria-hidden />{t("agent_auth_mode_local_acp")}
                  </Button> : <Button variant={providerChosen ? "secondary" : "outline"} aria-pressed={providerChosen} onClick={() => setProviderChosen(true)}>
                    <Bot aria-hidden />{t("agent_provider_group")}
                  </Button>}
                </div>
              </div>
              {providerChosen && !compatible.length && <div className="text-sm">
                {t("agent_no_compatible")} <Link className="text-primary underline" href={settingsSectionPath("providers")}>{t("onboarding:settings_providers_title")}</Link>
              </div>}
            </>
          )}
          {connection && (
            <>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="min-w-0 text-lg font-medium wrap-anywhere">{connection.display_name}</h2>
                <div className="flex flex-wrap gap-1">
                  <Button variant="outline" size="sm" disabled={busy} onClick={() => void run(async () => {
                    setResult(null);
                    setResult({ id: connection.id, response: await API.testAgentConnection(connection.id) });
                  })}><Play aria-hidden />{t("cred_test_label")}</Button>
                  <Button variant="ghost" size="icon-sm" disabled={busy} aria-label={t("cred_edit_label")}
                    onClick={() => setDialog({ edit: connection, initial: connection })}><Pencil aria-hidden /></Button>
                  <Button variant="ghost" size="icon-sm" disabled={busy} aria-label={t("cred_delete_label")}
                    onClick={() => setRemove(connection)}><Trash2 aria-hidden /></Button>
                </div>
              </div>
              <p className="text-sm wrap-anywhere text-muted-foreground" translate="no">
                {connection.auth_mode === "local_acp" ? [connection.cli_path, ...(connection.cli_args ?? [])].join(" ")
                  : [connection.account_label, connection.plan_tier].filter(Boolean).join(" · ")}
              </p>
              {result?.id === connection.id && <TestResultPanel result={result.response} />}
              {connection.auth_mode !== "local_acp" && <AgentCliSection key={connection.engine_kind} engineKind={connection.engine_kind} />}
              <div className="flex flex-wrap items-center justify-between gap-2 text-sm wrap-anywhere">
                {connection.model || t("agent_switch_model_cli_default")}
                {(current !== selected || defaults.model !== connection.model) && <Button disabled={busy} onClick={() => void run(async () => {
                  await API.activateAgentConnection(connection.id);
                  await afterChange(directKey(connection.id));
                })}>{t("agent_set_default")}</Button>}
              </div>
            </>
          )}
          {editingProvider && <ProviderTarget key={creating ?? providerKey(editingProvider)} groups={creating ? compatible : [editingProvider]}
            engine={creating} defaults={defaults} save={save} busy={busy} />}
          {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
          <SessionDefaults data={data} busy={busy} save={save} />
        </div>
      </div>
      {dialog && <AddCredentialModal open mode={dialog.edit ? "edit" : "create"} initial={dialog.initial}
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
              await afterChange(null);
            })}>{t("cred_delete_action")}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}

type SaveDefaults = (patch: AgentSessionConfigPatch) => Promise<boolean>;

function ProviderTarget({ groups, engine, defaults, busy, save }: {
  groups: AgentProviderGroup[];
  engine: string | null;
  defaults: AgentSessionDefaultsResponse;
  busy: boolean;
  save: SaveDefaults;
}) {
  const { t } = useTranslation("dashboard");
  const [changed, setChanged] = useState(false);
  const initial = groups.find((item) => item.provider_id === defaults.provider_id);
  const [provider, setProvider] = useState(initial?.provider_id);
  const [modelId, setModelId] = useState(initial ? defaults.model : null);
  const [routeId, setRouteId] = useState(initial ? `${defaults.engine_kind}:${defaults.wire_protocol}` : "");
  const group = groups.find((item) => item.provider_id === provider) ?? groups[0];
  const models = group.models.filter((item) => !engine || item.engine_options.some((route) => route.engine_kind === engine));
  const model = models.find((item) => item.model_id === modelId) ?? models[0];
  const routes = model.engine_options.filter((item) => !engine || item.engine_kind === engine)
    .map((item) => ({ ...item, value: `${item.engine_kind}:${item.wire_protocol}`,
      label: `${engines[item.engine_kind] ?? item.engine_kind} · ${t(`agent_protocol_${item.wire_protocol}`)}` }));
  const route = routes.find((item) => item.value === routeId) ?? routes[0];
  const isDefault = group.provider_id === defaults.provider_id && model.model_id === defaults.model &&
    route.engine_kind === defaults.engine_kind && route.wire_protocol === defaults.wire_protocol;
  const apply = async () => {
    const saved = await save({
      source_kind: "provider", provider_id: group.provider_id, model: model.model_id, engine_kind: route.engine_kind,
      wire_protocol: route.wire_protocol, reasoning_effort: isDefault ? defaults.reasoning_effort : null,
    });
    if (saved) setChanged(false);
    return saved;
  };
  useLeaveGuard({ scope: "agent-target", dirty: changed && !isDefault, saving: busy, save: apply });
  const link = providerSettingsPath(group.credential_type === "custom"
    ? { custom: group.credential_id, model: model.model_id } : { preset: group.provider_id, model: model.model_id });

  return (
    <div className="flex min-w-0 flex-col gap-4">
      {engine ? <AgentChoice label={t("providers")} value={group.provider_id}
        items={groups.map((item) => ({ value: item.provider_id, label: item.provider_name }))}
        onChange={(id) => { setChanged(true); setProvider(id); setModelId(null); setRouteId(""); }} disabled={busy} />
        : <h2 className="text-lg font-medium wrap-anywhere">{group.provider_name}</h2>}
      <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
        <span className="text-muted-foreground wrap-anywhere">
          {[group.plan_label, group.credential_label, t(`agent_billing_mode_${group.billing_mode}`)].filter(Boolean).join(" · ")}
        </span>
        <Link className="text-primary underline underline-offset-4" href={link}>{t("agent_manage_provider")}</Link>
      </div>
      <div className="grid min-w-0 gap-3 @4xl/page:grid-cols-2">
        <AgentChoice label={t("default_model")} value={model.model_id} disabled={busy}
          items={models.map((item) => ({ value: item.model_id, label: item.display_name || item.model_id }))}
          onChange={(id) => { setChanged(true); setModelId(id); setRouteId(""); }} />
        <AgentChoice label={t("agent_wire_protocol_label")} value={route.value} items={routes} disabled={busy || routes.length === 1} onChange={(id) => { setChanged(true); setRouteId(id); }} />
      </div>
      {!engine && <AgentCliSection key={route.engine_kind} engineKind={route.engine_kind} />}
      <div className="flex flex-wrap items-center gap-2">
        {isDefault && !engine
          ? <span className="inline-flex items-center gap-1 text-sm font-medium text-primary"><Check aria-hidden className="size-4" />{t("agent_is_default")}</span>
          : <Button disabled={busy} onClick={() => void apply()}>{t("agent_set_default")}</Button>}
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
    <section className="flex min-w-0 flex-col gap-3 border-t border-border pt-4">
      <h3 className="text-base font-medium">{t("agent_default_session_settings")}</h3>
      {source && (
        <>
          <p className="text-sm wrap-anywhere">{[source, defaults.model].filter(Boolean).join(" · ")}</p>
          {defaults.hide_reasoning_effort ? <p className="text-sm text-muted-foreground">{t("agent_reasoning_effort_hidden")}</p>
            : <AgentChoice label={t("agent_reasoning_effort_label")} value={defaults.reasoning_effort ?? "default"}
                disabled={busy || !efforts.length}
                items={[{ value: "default", label: t("agent_reasoning_effort_engine") },
                  ...efforts.map((value) => ({ value, label: t(`pm_cap_reasoning_effort_${value}`) }))]}
                onChange={(value) => void save({ reasoning_effort: efforts.find((effort) => effort === value) ?? null })} />}
          {!defaults.hide_reasoning_effort && !defaults.reasoning_efforts_known &&
            <p className="text-xs text-muted-foreground">{t("agent_reasoning_effort_unknown")}</p>}
        </>
      )}
      <div className="relative min-w-0 overflow-x-auto py-1">
        <ToggleGroup variant="outline" spacing={0} aria-label={t("agent_permission_title")} value={[current]}
          onValueChange={([value]) => {
            const mode = ALL_PERMISSION_MODES.find((item) => item === value);
            if (mode && mode !== current) void save({ permission_mode: mode });
          }}>
          {ALL_PERMISSION_MODES.map((mode) => (
            <ToggleGroupItem key={mode} value={mode} className="aria-pressed:bg-primary aria-pressed:text-primary-foreground"
              disabled={busy || (!!caps && (!caps.supported_permission_modes.includes(mode) ||
                (mode === "approval-required" && !caps.enforces_approval_required)))}>
              {t(`agent_permission_mode_${mode.replaceAll("-", "_")}`)}
            </ToggleGroupItem>
          ))}
        </ToggleGroup>
      </div>
      <p className="text-sm text-muted-foreground">
        {defaults.permission_fallback_reason && t("agent_permission_fallback")}{" "}
        {current === "auto" && caps?.native_auto ? t("agent_auto_native") : t(`agent_permission_desc_${current.replaceAll("-", "_")}`)}
      </p>
    </section>
  );
}
