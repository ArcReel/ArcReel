import { CheckCircle, Copy, Download, ExternalLink, Loader2, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useEffectEvent, useMemo, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { Link, useLocation } from "wouter";
import { settingsSectionPath } from "@/app-routes";
import { useHarnessStatusStore } from "@/stores/harness-status-store";
import { API, ApiRequestError } from "@/api";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { useConfirmLeave, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { useCredentialForm } from "@/hooks/useCredentialForm";
import type {
  AcpRegistryEntry,
  CreateAgentRequest,
  EngineAuthProbe,
  OAuthLoginStart,
} from "@/types/agent/agent-connection";
import { copyText } from "@/utils/clipboard";
import { errMsg } from "@/utils/async";

import { isHarnessJobRunning, useHarnessJob } from "./useHarnessJob";
import { StableButtonLabel } from "./StableButtonLabel";
import { ACP_CUSTOM_PRESET_ID, AcpLocalCommandEditor } from "./AcpLocalCommandEditor";

const ANTIGRAVITY_PRESET_ID = "antigravity";
interface Props {
  open: boolean;
  preset?: AcpRegistryEntry;
  mode?: "create" | "edit";
  initial?: Partial<CreateAgentRequest>;
  onSubmit: (req: CreateAgentRequest) => Promise<void>;
  onClose: () => void;
  onClosed?: () => void;
  onCancel?: () => void;
  children?: ReactNode;
}

type PickerProps = Pick<Props, "open" | "mode" | "onClose" | "onClosed"> & { children: ReactNode; busy: boolean };

export function AddCredentialModal(props: Props | PickerProps) {
  const { t } = useTranslation("dashboard");
  const confirmLeave = useConfirmLeave();
  const [submitting, setSubmitting] = useState(false);
  const exited = useRef(false);
  const picking = !("onSubmit" in props);
  useEffect(() => {
    if (props.open && !picking) exited.current = false;
  }, [props.open, picking]);
  // 本地放弃会依次触发离开回调和表单的 discard，外部导航只触发 discard。
  const discard = () => {
    if (picking || exited.current) return;
    exited.current = true;
    (props.onCancel ?? props.onClose)();
  };
  const cancel = () => {
    if (picking) {
      if (!props.busy) props.onClose();
    } else if (!submitting) {
      exited.current = false;
      confirmLeave(discard, { scope: "direct-agent" });
    }
  };

  return (
    <Dialog open={props.open} onOpenChange={next => { if (!next) cancel(); }}
      onOpenChangeComplete={next => { if (!next) props.onClosed?.(); }}>
      <DialogContent size="lg" className="@container/page">
        <DialogHeader>
          <DialogTitle>{t(props.mode === "edit" ? "edit_credential_title" : "add_credential")}</DialogTitle>
        </DialogHeader>
        {/* 预设详情沿用当前弹窗，返回时保留已加载的列表和搜索词。 */}
        <div hidden={!picking} className={picking ? "contents" : undefined}>{props.children}</div>
        {!picking && <DirectAgentForm {...props} onSaved={() => {
          exited.current = true;
          props.onClose();
        }} discard={discard} cancel={cancel} submitting={submitting} setSubmitting={setSubmitting} />}
      </DialogContent>
    </Dialog>
  );
}

function DirectAgentForm({
  open,
  preset,
  mode = "create",
  initial,
  onSubmit,
  onClose,
  onCancel,
  onSaved,
  discard,
  cancel,
  submitting,
  setSubmitting,
}: Props & { onSaved: () => void; discard: () => void; cancel: () => void; submitting: boolean; setSubmitting: (value: boolean) => void }) {
  const { t } = useTranslation("dashboard");
  const form = useCredentialForm(initial);
  const [submitError, setSubmitError] = useState<string | null>(null);

  const [oauthProbe, setOauthProbe] = useState<EngineAuthProbe | null>(null);
  const [oauthProbeError, setOauthProbeError] = useState<string | null>(null);
  const [probingOAuth, setProbingOAuth] = useState(false);
  const [oauthLogin, setOauthLogin] = useState<OAuthLoginStart | null>(null);
  const [oauthCallbackInput, setOauthCallbackInput] = useState("");
  const [loginError, setLoginError] = useState<string | null>(null);
  const [callbackError, setCallbackError] = useState<string | null>(null);
  const [busyLoginOperation, setBusyLoginOperation] = useState<number | null>(null);
  const oauthBusy = busyLoginOperation !== null;

  const loginOperation = useRef(0);
  const probeController = useRef<AbortController | null>(null);

  const isLocalAcp = form.authMode === "local_acp";
  const isAntigravity = !isLocalAcp && form.engineKind === "acp";
  const isCodex = form.engineKind === "codex";
  const engineName = isCodex ? "Codex" : isAntigravity ? "Antigravity" : "Claude Code";
  const title = t(isCodex ? "agent_oauth_codex_title" : isAntigravity ? "agent_oauth_antigravity_title" : "agent_oauth_claude_title");
  const description = t(isCodex ? "agent_oauth_codex_desc" : isAntigravity ? "agent_oauth_antigravity_desc" : "agent_oauth_claude_desc");
  const activeOAuthEngine = form.engineKind;

  const oauthScope = useMemo(
    () => ({
      engine_kind: activeOAuthEngine,
      state_dir: initial?.state_dir ?? undefined,
      cli_path: initial?.cli_path ?? undefined,
    }),
    [activeOAuthEngine, initial?.state_dir, initial?.cli_path],
  );

  const runOAuthProbe = useCallback(
    async (options?: { preserveCompletedLogin?: boolean }) => {
      probeController.current?.abort();
      const controller = new AbortController();
      probeController.current = controller;
      setProbingOAuth(true);
      setOauthProbeError(null);
      try {
        const res = await API.probeAgentOAuth(oauthScope, { signal: controller.signal });
        if (!controller.signal.aborted) {
          setOauthProbe(res);
          setOauthProbeError(null);
        }
      } catch (err) {
        if (controller.signal.aborted) return;
        setOauthProbe((prev) => (prev?.logged_in ? null : prev));
        if (!options?.preserveCompletedLogin) {
          setOauthLogin((prev) => (prev?.status === "completed" ? null : prev));
        }
        setOauthProbeError(errMsg(err));
      } finally {
        if (!controller.signal.aborted) setProbingOAuth(false);
      }
    },
    [oauthScope],
  );

  useEffect(() => {
    if (!open || mode !== "create" || isLocalAcp) return;
    let cancelled = false;
    void Promise.resolve().then(() => {
      if (!cancelled) void runOAuthProbe();
    });
    return () => {
      cancelled = true;
    };
  }, [open, mode, isLocalAcp, runOAuthProbe]);

  useEffect(
    () => () => {
      loginOperation.current += 1;
      setBusyLoginOperation(null);
      probeController.current?.abort();
    },
    [open],
  );

  const applyLoginResult = (result: OAuthLoginStart) => {
    setOauthLogin(result);
    setLoginError(null);
    if (result.status !== "pending") setCallbackError(null);
    if (result.status === "completed") {
      setOauthCallbackInput("");
      setOauthProbe(null);
      setOauthProbeError(null);
      void runOAuthProbe({ preserveCompletedLogin: true });
    }
  };
  const applyPolledLogin = useEffectEvent(applyLoginResult);

  const verifying = oauthLogin?.status === "verifying";
  const activeLoginId = oauthLogin?.status === "pending" || verifying ? oauthLogin.login_id : null;
  const loginEngine = oauthLogin?.engine_kind;
  useEffect(() => {
    if (!open || isLocalAcp || oauthBusy || !activeLoginId || !loginEngine) return;
    const controller = new AbortController();
    const operation = loginOperation.current;
    let inFlight = false;
    const poll = async () => {
      if (inFlight) return;
      inFlight = true;
      try {
        const result = await API.pollAgentOAuthLogin(activeLoginId, loginEngine, { signal: controller.signal });
        if (controller.signal.aborted || operation !== loginOperation.current) return;
        applyPolledLogin(result);
      } catch (err) {
        if (controller.signal.aborted || operation !== loginOperation.current) return;
        setLoginError(errMsg(err));
        if (err instanceof ApiRequestError && err.status === 404) {
          setOauthLogin(null);
          setCallbackError(null);
        }
      } finally {
        inFlight = false;
      }
    };
    const timer = setInterval(() => void poll(), 2000);
    return () => {
      clearInterval(timer);
      controller.abort();
    };
  }, [open, isLocalAcp, oauthBusy, activeLoginId, loginEngine]);

  const submitLoginAction = async (
    request: () => Promise<OAuthLoginStart>,
    reportError = setLoginError,
  ) => {
    const operation = ++loginOperation.current;
    setBusyLoginOperation(operation);
    setCallbackError(null);
    setLoginError(null);
    setSubmitError(null);
    setOauthProbeError(null);
    try {
      const result = await request();
      if (operation === loginOperation.current) applyLoginResult(result);
    } catch (err) {
      if (operation === loginOperation.current) reportError(errMsg(err));
    } finally {
      setBusyLoginOperation((current) => (current === operation ? null : current));
    }
  };

  const handleStartOAuth = () => {
    probeController.current?.abort();
    setProbingOAuth(false);
    setOauthLogin(null);
    setOauthCallbackInput("");
    void submitLoginAction(() => API.startAgentOAuthLogin({ ...oauthScope, mode: "remote_callback" }));
  };

  const input = oauthCallbackInput.trim();
  const callbackUrl = /^https?:\/\//i.test(input) && URL.canParse(input);
  const handleCompleteOAuthCallback = () => {
    if (!oauthLogin || !input) return;
    void submitLoginAction(
      () => API.completeAgentOAuthCallback(oauthLogin.login_id, {
        engine_kind: oauthLogin.engine_kind,
        ...(callbackUrl ? { callback_url: input } : { code: input }),
      }),
      setCallbackError,
    );
  };

  const interaction = oauthLogin?.interaction;
  const link = interaction?.authorize_url ?? oauthLogin?.authorize_url;
  const authorization = link && URL.canParse(link) && new URL(link).protocol === "https:" ? new URL(link) : null;
  const code = interaction?.user_code ?? oauthLogin?.user_code;
  const kind = interaction?.kind ?? (code ? "device_code" : "paste_code");
  const urlOnly = kind === "paste_callback_url";
  const paste = urlOnly || kind === "paste_code";
  const callbackReady = urlOnly ? callbackUrl : !!input;
  const completedLogin = oauthLogin?.status === "completed" ? oauthLogin : null;
  const detectedAccount = oauthProbe?.logged_in ? oauthProbe
    : !oauthProbe || oauthProbe.auth_status === "unchecked" ? completedLogin : null;
  const account = completedLogin ? detectedAccount : detectedAccount ?? initial;
  const accountChanged = (["account_ref", "account_label", "plan_tier"] as const).some(
    (key) => (account?.[key] ?? null) !== (initial?.[key] ?? null),
  );

  const handleSubmit = async () => {
    setSubmitting(true);
    setSubmitError(null);
    try {
      const req = form.buildRequest();
      if (isLocalAcp) {
        await onSubmit({
          ...req,
          preset_id: initial?.preset_id || ACP_CUSTOM_PRESET_ID,
        });
      } else {
        await onSubmit({
          ...req,
          engine_kind: activeOAuthEngine,
          preset_id: isAntigravity ? ANTIGRAVITY_PRESET_ID : undefined,
          account_ref: account?.account_ref,
          account_label: account?.account_label,
          plan_tier: account?.plan_tier,
        });
      }
      onSaved();
      return true;
    } catch (err) {
      setSubmitError(errMsg(err));
      return false;
    } finally {
      setSubmitting(false);
    }
  };

  const changed = form.isDirty || (mode === "edit" && accountChanged);
  const submitDisabled =
    submitting ||
    (mode === "edit" && !changed) ||
    (isLocalAcp
      ? !form.cliPath.trim()
      : oauthBusy ||
        Boolean(activeLoginId) ||
        Boolean(oauthProbeError && !detectedAccount) ||
        Boolean(completedLogin && !account?.account_ref && !account?.account_label) ||
        (mode === "create" && (probingOAuth || !detectedAccount)));

  useLeaveGuard({
    scope: "direct-agent",
    dirty: open && (changed || !!oauthCallbackInput || !!completedLogin),
    saving: submitting,
    save: submitDisabled ? null : handleSubmit,
    discard,
  });

  return (
    <>
      <DialogBody>
        <div className="flex flex-col gap-5">
          <div className="flex flex-col gap-4 rounded-lg border border-border bg-muted/30 p-4">
            {isLocalAcp ? (
              <AcpLocalCommandEditor
                selectedEntry={preset}
                cliPath={form.cliPath}
                cliArgs={form.cliArgs}
                onChangeCliPath={form.setCliPath}
                onChangeCliArgs={form.setCliArgs}
              />
            ) : (
              <div role="group" aria-label={title} className="flex flex-col gap-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-sm font-medium">
                    {mode === "edit" ? `${t("agent_engine_override_label")} · ${engineName}` : title}
                  </span>
                  {!activeLoginId && (
                    <Button variant="outline" size="xs" disabled={probingOAuth || oauthBusy}
                      onClick={() => void runOAuthProbe()}>
                      {probingOAuth ? <Loader2 aria-hidden className="motion-safe:animate-spin" /> : <RefreshCw aria-hidden />}
                      {t("agent_oauth_recheck")}
                    </Button>
                  )}
                </div>
                {activeLoginId && oauthLogin ? (
                  <>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span role="status" className="inline-flex items-center gap-2 text-sm font-medium">
                        <Loader2 aria-hidden className="size-4 text-primary motion-safe:animate-spin" />
                        {t(verifying ? "agent_oauth_verifying" : "agent_oauth_waiting")}
                      </span>
                      <Button variant="ghost" size="sm" disabled={oauthBusy} onClick={handleStartOAuth}>
                        {t("agent_oauth_restart")}
                      </Button>
                    </div>
                    {oauthLogin.status_message && (
                      <p className="text-xs text-muted-foreground wrap-anywhere">{oauthLogin.status_message}</p>
                    )}
                    {authorization ? (
                      <div className="flex flex-wrap items-center gap-2">
                        <a href={authorization.href} target="_blank" rel="noopener noreferrer"
                          className="inline-flex min-w-0 flex-1 basis-48 items-center gap-2 rounded-lg text-sm font-medium text-primary hover:underline focus-visible:ring-2 focus-visible:ring-ring">
                          <ExternalLink aria-hidden className="size-4 shrink-0" />
                          <span>{t("agent_oauth_open_url_hint")}</span>
                          <span className="truncate text-xs text-muted-foreground" translate="no">{authorization.host}</span>
                        </a>
                        {paste && <CopyValue key={authorization.href} value={authorization.href} label={t("agent_oauth_copy")} />}
                      </div>
                    ) : !verifying && (
                      <div aria-hidden className="h-7 rounded-lg bg-muted motion-safe:animate-pulse" />
                    )}
                    {kind === "device_code" && code && (
                      <div className="flex flex-col gap-2">
                        <p className="text-xs text-muted-foreground">{t("agent_oauth_device_code_hint")}</p>
                        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-card px-3 py-2">
                          <code translate="no" className="select-all font-mono text-xl font-semibold tracking-wider wrap-anywhere">{code}</code>
                          <CopyValue key={code} value={code} label={t("agent_oauth_copy_code")} />
                        </div>
                      </div>
                    )}
                    {paste && authorization && (
                      <div className="flex flex-col gap-2 border-t border-border/70 pt-3">
                        <label htmlFor="oauth-callback" className="text-sm/6 text-muted-foreground">
                          {t(urlOnly ? "agent_oauth_callback_help" : "agent_oauth_code_help")}
                        </label>
                        <div className="flex flex-wrap items-center gap-2">
                          <Input id="oauth-callback" autoComplete="off" spellCheck={false}
                            aria-invalid={!!callbackError} aria-describedby={callbackError ? "oauth-callback-error" : undefined}
                            value={oauthCallbackInput} onChange={(event) => {
                              setOauthCallbackInput(event.target.value);
                              setCallbackError(null);
                            }}
                            placeholder={t(urlOnly ? "agent_oauth_url_placeholder" : "agent_oauth_code_placeholder")}
                            disabled={oauthBusy || verifying} className="min-w-0 flex-1 basis-48" />
                          <Button disabled={oauthBusy || verifying || !callbackReady} onClick={handleCompleteOAuthCallback}>
                            {oauthBusy && <Loader2 aria-hidden className="motion-safe:animate-spin" />}
                            {t("agent_oauth_submit_callback")}
                          </Button>
                        </div>
                      </div>
                    )}
                  </>
                ) : detectedAccount ? (
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="inline-flex min-w-0 items-center gap-2 rounded-md border border-good/40 bg-good/10 px-3 py-2 text-xs text-good">
                      <CheckCircle aria-hidden className="size-4 shrink-0" />
                      <span className="wrap-anywhere">
                        {t("agent_oauth_detected_account", {
                          account: detectedAccount.account_label || detectedAccount.account_ref || engineName,
                        })}
                        {detectedAccount.plan_tier ? ` · ${detectedAccount.plan_tier}` : ""}
                      </span>
                    </div>
                    <Button variant="outline" size="sm" disabled={oauthBusy} onClick={handleStartOAuth}>
                      {t("agent_oauth_switch_account")}
                    </Button>
                  </div>
                ) : oauthProbe && !oauthProbe.cli_installed ? (
                  <OAuthInstall kind={activeOAuthEngine} name={engineName} open={open} onClose={onClose} onInstalled={runOAuthProbe} />
                ) : (
                  <>
                    <p className="text-sm text-muted-foreground">
                      {oauthProbe?.auth_status === "unchecked" ? t("agent_oauth_unchecked_hint") : description}
                    </p>
                    <Button className="self-start" disabled={oauthBusy} onClick={handleStartOAuth}>
                      {oauthBusy && <Loader2 aria-hidden className="motion-safe:animate-spin" />}
                      {t("agent_oauth_login_remote")}
                    </Button>
                  </>
                )}
                {oauthProbeError && <p role="alert" className="text-xs text-destructive wrap-anywhere">{oauthProbeError}</p>}
                {loginError && <p role="alert" className="text-xs text-destructive wrap-anywhere">{loginError}</p>}
                {oauthLogin?.status === "failed" && (
                  <p role="alert" className="text-xs text-destructive wrap-anywhere">{oauthLogin.error || t("auth:login_failed")}</p>
                )}
                {callbackError && <p id="oauth-callback-error" role="alert" className="text-xs text-destructive wrap-anywhere">{callbackError}</p>}
              </div>
            )}
          </div>
          <Field label={t("display_name")} htmlFor="cred-name">
            <Input
              id="cred-name"
              value={form.displayName}
              onChange={(e) => form.setDisplayName(e.target.value)}
              placeholder={isLocalAcp ? t("acp_local_name_placeholder")
                : detectedAccount?.account_label ? `${engineName} (${detectedAccount.account_label})`
                : t(isCodex ? "agent_oauth_codex_name_placeholder" : isAntigravity ? "agent_oauth_antigravity_name_placeholder" : "agent_oauth_name_placeholder")}
            />
          </Field>
          {mode === "edit" && (
            <details>
              <summary className="cursor-pointer text-sm font-medium">{t("agent_custom_models")}</summary>
              <ModelChoices form={form} probe={oauthProbe} />
            </details>
          )}
        </div>
      </DialogBody>
      <DialogFooter>
        {submitError && <p role="alert" className="mr-auto min-w-0 text-sm text-destructive wrap-anywhere">{submitError}</p>}
        <Button variant="outline" onClick={cancel} disabled={submitting}>
          {t(onCancel ? "common:back" : "common:cancel")}
        </Button>
        <Button onClick={() => void handleSubmit()} disabled={submitDisabled}>
          {submitting && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
          {mode === "edit" ? t("common:save") : t("common:add")}
        </Button>
      </DialogFooter>
    </>
  );
}

function OAuthInstall({ kind, name, open, onClose, onInstalled }: {
  kind: string;
  name: string;
  open: boolean;
  onClose: () => void;
  onInstalled: () => Promise<void>;
}) {
  const { t } = useTranslation("dashboard");
  const confirmLeave = useConfirmLeave();
  const [, navigate] = useLocation();
  const status = useHarnessStatusStore(s => s.engines.find(item => item.engine_kind === kind));
  useEffect(() => {
    const store = useHarnessStatusStore.getState();
    if (open && !status && !store.loading) void store.loadStatus();
  }, [open, status]);
  const installable = !!status && (isHarnessJobRunning(status.job) || (status.can_install && !status.installed));
  const job = useHarnessJob(open && installable ? status : undefined, onInstalled);
  const harnessPath = settingsSectionPath("agent-harness");
  return (
    <div className="flex flex-col items-start gap-2 text-sm text-muted-foreground">
      <p>{t("agent_oauth_install_first", { name })}</p>
      <div className="flex flex-wrap items-center gap-3">
        {installable && <HarnessInstall name={name} job={job} />}
        <Link
          href={harnessPath}
          onClick={(event) => {
            event.preventDefault();
            confirmLeave(() => {
              onClose();
              navigate(harnessPath);
            }, { scope: "direct-agent" });
          }}
          className="text-xs text-primary hover:underline"
        >
          {t("agent_harness_manual")} →
        </Link>
      </div>
    </div>
  );
}

export function HarnessInstall({ name, job }: { name: string; job: ReturnType<typeof useHarnessJob> }) {
  const { t } = useTranslation("dashboard");
  return (
    <div className="flex flex-wrap items-center gap-2">
      {job.phase && (
        <span role="status" className="inline-flex items-center gap-1 text-xs text-primary">
          <Loader2 aria-hidden className="size-3.5 motion-safe:animate-spin" />{job.phase}
        </span>
      )}
      <Button type="button" variant={job.active ? "outline" : "default"} size="sm" disabled={job.disabled} onClick={job.act}>
        {job.pending ? <Loader2 aria-hidden className="motion-safe:animate-spin" /> : !job.active && <Download aria-hidden />}
        {job.active ? t("common:cancel") : t("agent_harness_install", { name })}
      </Button>
      {job.error && <p role="alert" className="text-xs text-destructive">{job.error}</p>}
    </div>
  );
}

function CopyValue({ value, label }: { value: string; label: string }) {
  const { t } = useTranslation("common");
  const [copyState, setCopyState] = useState<"idle" | "copied" | "manual">("idle");
  useEffect(() => {
    if (copyState !== "copied") return;
    const timer = setTimeout(() => setCopyState("idle"), 2000);
    return () => clearTimeout(timer);
  }, [copyState]);

  return (
    <>
      <Button variant="outline" size="sm" onClick={() => void copyText(value).then(
        () => setCopyState("copied"), () => setCopyState("manual"),
      )}>
        {copyState === "copied" ? <CheckCircle aria-hidden className="text-good" /> : <Copy aria-hidden />}
        <StableButtonLabel active={copyState === "copied"} label={label} alternate={t("copied")} />
      </Button>
      {copyState === "manual" && (
        <Input readOnly aria-label={label} value={value} onFocus={(event) => event.target.select()} />
      )}
    </>
  );
}

function Field({
  label,
  htmlFor,
  children,
}: {
  label: string;
  htmlFor?: string;
  children: ReactNode;
}) {
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={htmlFor} className="text-sm font-medium">
        {label}
      </label>
      {children}
    </div>
  );
}

function ModelChoices({ form, probe }: {
  form: ReturnType<typeof useCredentialForm>;
  probe: EngineAuthProbe | null;
}) {
  const { t } = useTranslation("dashboard");
  const [draft, setDraft] = useState("");
  const suggested = (probe?.available_models ?? []).flatMap((item) => {
    const id = item.model_id ?? item.modelId ?? item.id ?? item.model;
    return typeof id === "string" && id.trim() ? [id.trim()] : [];
  });
  const choices = [...new Set([...form.models, ...suggested])];
  const add = () => {
    const id = draft.trim();
    if (!id) return;
    if (!form.models.includes(id)) form.setModels([...form.models, id]);
    setDraft("");
  };
  return (
    <div className="mt-3">
      <Field label={t("agent_candidates")} htmlFor="candidate-id">
        <div className="flex items-center gap-2">
          <Input id="candidate-id" mono placeholder="Model ID" maxLength={128} value={draft}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.nativeEvent.isComposing) { event.preventDefault(); add(); }
            }} />
          <Button variant="outline" disabled={!draft.trim()} onClick={add}>{t("agent_add_model")}</Button>
        </div>
        <div className="flex flex-wrap gap-2">
          {choices.map((id) => {
            const selected = form.models.includes(id);
            return (
              <Button key={id} size="sm" variant={selected ? "secondary" : "outline"} aria-pressed={selected}
                onClick={() => {
                  form.setModels(selected ? form.models.filter((item) => item !== id) : [...form.models, id]);
                }}>
                {selected && <CheckCircle aria-hidden />}<span className="truncate">{id}</span>
              </Button>
            );
          })}
        </div>
      </Field>
    </div>
  );
}
