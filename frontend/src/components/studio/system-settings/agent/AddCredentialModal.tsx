import { CheckCircle, Copy, ExternalLink, Loader2, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useEffectEvent, useMemo, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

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

import { ALL_REASONING_EFFORTS } from "@/types/system/system";
import { StableButtonLabel } from "./StableButtonLabel";
import { AgentChoice } from "./AgentChoice";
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
  const saved = useRef(false);
  const picking = !("onSubmit" in props);
  const cancel = () => {
    if (picking) {
      if (!props.busy) props.onClose();
    } else if (!submitting) {
      saved.current = false;
      confirmLeave(() => {
        // 保存并离开会在提交成功后继续执行此回调，退出动画期间保留详情。
        if (!saved.current) (props.onCancel ?? props.onClose)();
      }, { scope: "direct-agent" });
    }
  };

  return (
    <Dialog open={props.open} onOpenChange={next => { if (!next) cancel(); }}
      onOpenChangeComplete={next => { if (!next) props.onClosed?.(); }}>
      <DialogContent size="lg" className={props.mode === "edit" ? undefined : "@container/page h-[46rem]"}>
        <DialogHeader>
          <DialogTitle>{t(props.mode === "edit" ? "edit_credential_title" : "add_credential")}</DialogTitle>
        </DialogHeader>
        {/* 预设详情沿用当前弹窗，返回时保留已加载的列表和搜索词。 */}
        <div hidden={!picking} className={picking ? "contents" : undefined}>{props.children}</div>
        {!picking && <DirectAgentForm {...props} onSaved={() => {
          saved.current = true;
          props.onClose();
        }} cancel={cancel} submitting={submitting} setSubmitting={setSubmitting} />}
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
  cancel,
  submitting,
  setSubmitting,
}: Props & { onSaved: () => void; cancel: () => void; submitting: boolean; setSubmitting: (value: boolean) => void }) {
  const { t } = useTranslation("dashboard");
  const form = useCredentialForm(initial, mode);
  const [submitError, setSubmitError] = useState<string | null>(null);

  const [oauthProbe, setOauthProbe] = useState<EngineAuthProbe | null>(null);
  const [oauthProbeError, setOauthProbeError] = useState<string | null>(null);
  const [probingOAuth, setProbingOAuth] = useState(false);
  const [oauthLogin, setOauthLogin] = useState<OAuthLoginStart | null>(null);
  const [oauthCallbackInput, setOauthCallbackInput] = useState("");
  const [callbackError, setCallbackError] = useState<string | null>(null);
  const [busyLoginOperation, setBusyLoginOperation] = useState<number | null>(null);
  const oauthBusy = busyLoginOperation !== null;

  const loginOperation = useRef(0);
  const probeController = useRef<AbortController | null>(null);

  const isLocalAcp = form.authMode === "local_acp";
  const isAntigravity = !isLocalAcp && form.engineKind === "acp";
  const isCodexOAuth = !isLocalAcp && form.engineKind === "codex";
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
      probeController.current?.abort();
    },
    [open],
  );

  const applyLoginResult = (result: OAuthLoginStart) => {
    setOauthLogin(result);
    setSubmitError(result.status === "failed" ? result.error || t("auth:login_failed") : null);
    if (result.status === "completed") {
      setCallbackError(null);
      setOauthCallbackInput("");
      setOauthProbe(null);
      setOauthProbeError(null);
      void runOAuthProbe({ preserveCompletedLogin: true });
    }
  };
  const applyPolledLogin = useEffectEvent(applyLoginResult);

  const pendingLoginId = oauthLogin?.status === "pending" ? oauthLogin.login_id : null;
  const loginEngine = oauthLogin?.engine_kind;
  useEffect(() => {
    if (!open || isLocalAcp || oauthBusy || !pendingLoginId || !loginEngine) return;
    const controller = new AbortController();
    const operation = loginOperation.current;
    let inFlight = false;
    const poll = async () => {
      if (inFlight) return;
      inFlight = true;
      try {
        const result = await API.pollAgentOAuthLogin(pendingLoginId, loginEngine, { signal: controller.signal });
        if (controller.signal.aborted || operation !== loginOperation.current) return;
        applyPolledLogin(result);
      } catch (err) {
        if (controller.signal.aborted || operation !== loginOperation.current) return;
        setSubmitError(errMsg(err));
        if (err instanceof ApiRequestError && err.status === 404) setOauthLogin(null);
      } finally {
        inFlight = false;
      }
    };
    const timer = setInterval(() => void poll(), 2000);
    return () => {
      clearInterval(timer);
      controller.abort();
    };
  }, [open, isLocalAcp, oauthBusy, pendingLoginId, loginEngine]);

  const submitLoginAction = async (
    request: () => Promise<OAuthLoginStart>,
    reportError = setSubmitError,
  ) => {
    const operation = ++loginOperation.current;
    setBusyLoginOperation(operation);
    setCallbackError(null);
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

  const [copyState, setCopyState] = useState<"idle" | "copied" | "manual">("idle");
  useEffect(() => {
    if (copyState !== "copied") return;
    const timer = setTimeout(() => setCopyState("idle"), 2000);
    return () => clearTimeout(timer);
  }, [copyState]);

  const handleStartOAuth = () => {
    setCopyState("idle");
    setOauthLogin(null);
    setOauthCallbackInput("");
    return submitLoginAction(() => API.startAgentOAuthLogin({ ...oauthScope, mode: "remote_callback" }));
  };

  const handleCompleteOAuthCallback = () => {
    const input = oauthCallbackInput.trim();
    if (!oauthLogin || !input) return;
    return submitLoginAction(
      () => API.completeAgentOAuthCallback(oauthLogin.login_id, {
        engine_kind: oauthLogin.engine_kind,
        ...(/^https?:\/\//i.test(input) ? { callback_url: input } : { code: input }),
      }),
      setCallbackError,
    );
  };

  const link = pendingLoginId ? oauthLogin?.authorize_url : null;
  const authorization = link && URL.canParse(link) && new URL(link).protocol === "https:" ? new URL(link) : null;
  const callbackReady = isCodexOAuth
    ? /^https?:\/\/(localhost|127\.0\.0\.1):\d+\/[^?#]*\?.+/i.test(oauthCallbackInput.trim())
    : !!oauthCallbackInput.trim();
  const completedLogin = oauthLogin?.status === "completed" ? oauthLogin : null;
  const detectedAccount = oauthProbe ? (oauthProbe.logged_in ? oauthProbe : null) : completedLogin;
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
          source_kind: "local_acp",
          engine_kind: "acp",
          preset_id: initial?.preset_id || ACP_CUSTOM_PRESET_ID,
          cli_path: form.cliPath.trim(),
          cli_args: form.cliArgs,
        });
      } else {
        await onSubmit({
          ...req,
          source_kind: "oauth",
          engine_kind: activeOAuthEngine,
          preset_id: isAntigravity ? ANTIGRAVITY_PRESET_ID : undefined,
          cli_path: undefined,
          cli_args: undefined,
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
        Boolean(pendingLoginId) ||
        Boolean(oauthProbeError && !detectedAccount) ||
        Boolean(completedLogin && !account?.account_ref && !account?.account_label) ||
        (mode === "create" && (probingOAuth || !detectedAccount)));

  useLeaveGuard({
    scope: "direct-agent",
    dirty: open && (changed || !!oauthCallbackInput || !!completedLogin),
    saving: submitting,
    save: submitDisabled ? null : handleSubmit,
    discard: onCancel ?? onClose,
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
                <>
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex flex-col gap-0.5">
                      <span className="text-sm font-medium">
                        {t(
                          isCodexOAuth
                            ? "agent_oauth_codex_title"
                            : isAntigravity
                              ? "agent_oauth_antigravity_title"
                              : "agent_oauth_claude_title",
                        )}
                      </span>
                      <span className="text-xs text-muted-foreground">
                        {t(
                          isCodexOAuth
                            ? "agent_oauth_codex_desc"
                            : isAntigravity
                              ? "agent_oauth_antigravity_desc"
                              : "agent_oauth_claude_desc",
                        )}
                      </span>
                    </div>
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      disabled={probingOAuth}
                      onClick={() => void runOAuthProbe()}
                    >
                      {probingOAuth ? (
                        <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />
                      ) : (
                        <RefreshCw aria-hidden data-icon="inline-start" />
                      )}
                      {t("agent_oauth_recheck")}
                    </Button>
                  </div>

                  {detectedAccount && !pendingLoginId ? (
                    <div className="flex items-center gap-2 rounded-md border border-good/40 bg-good/10 px-3 py-2 text-xs text-good">
                      <CheckCircle aria-hidden className="size-4 shrink-0" />
                      <span>
                        {t("agent_oauth_detected_account", {
                          account:
                            detectedAccount.account_label ||
                            detectedAccount.account_ref ||
                            (isCodexOAuth ? "Codex" : isAntigravity ? "Antigravity" : "Claude"),
                        })}
                        {detectedAccount.plan_tier ? ` · ${detectedAccount.plan_tier}` : ""}
                      </span>
                    </div>
                  ) : !pendingLoginId && !oauthProbeError && oauthProbe && !oauthProbe.cli_installed ? (
                    <p className="text-sm text-muted-foreground">{t("agent_oauth_install_first")}</p>
                  ) : (
                    <div className="flex flex-col gap-4 rounded-xl bg-card/75 p-4 ring-1 ring-border/70">
                      {oauthProbeError && <p role="alert" className="text-xs text-destructive">{oauthProbeError}</p>}
                      <div className="flex min-h-18 flex-col justify-center gap-4">
                        {pendingLoginId ? (
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span role="status" className="inline-flex items-center gap-2 text-sm font-medium">
                              <Loader2 aria-hidden className="size-4 text-primary motion-safe:animate-spin" />
                              {t("agent_oauth_waiting")}
                            </span>
                            <Button variant="ghost" size="sm" disabled={oauthBusy} onClick={() => void handleStartOAuth()}>
                              {t("agent_oauth_restart")}
                            </Button>
                          </div>
                        ) : (
                          <Button className="self-center" disabled={oauthBusy} onClick={() => void handleStartOAuth()}>
                            {oauthBusy && <Loader2 aria-hidden className="motion-safe:animate-spin" />}
                            {t("agent_oauth_login_remote")}
                          </Button>
                        )}
                        {authorization && link ? (
                          <div className="flex flex-wrap items-center gap-2 motion-safe:animate-in motion-safe:fade-in-0 motion-safe:duration-200">
                            <a href={link} target="_blank" rel="noopener noreferrer"
                              className="inline-flex min-w-0 flex-1 basis-48 items-center gap-2 rounded-lg text-sm font-medium text-primary hover:underline focus-visible:ring-2 focus-visible:ring-ring">
                              <ExternalLink aria-hidden className="size-4 shrink-0" />
                              <span>{t("agent_oauth_open_url_hint")}</span>
                              <span className="truncate text-xs text-muted-foreground" translate="no">{authorization.host}</span>
                            </a>
                            <Button variant="outline" size="sm" onClick={() => void copyText(link).then(
                              () => setCopyState("copied"), () => setCopyState("manual"),
                            )}>
                              {copyState === "copied" ? <CheckCircle aria-hidden className="text-good" /> : <Copy aria-hidden />}
                              <StableButtonLabel active={copyState === "copied"} label={t("agent_oauth_copy")} alternate={t("common:copied")} />
                            </Button>
                            {copyState === "manual" && (
                              <Input readOnly aria-label={t("agent_oauth_copy")} value={link} onFocus={(event) => event.target.select()} />
                            )}
                          </div>
                        ) : pendingLoginId && (
                          <div aria-hidden className="h-7 rounded-lg bg-muted motion-safe:animate-pulse" />
                        )}
                      </div>
                      {oauthLogin?.user_code ? (
                        <p className="text-sm">{t("agent_oauth_device_code_hint", { code: oauthLogin.user_code })}</p>
                      ) : oauthLogin?.status !== "failed" && (
                        <div className="flex flex-col gap-2 border-t border-border/70 pt-3">
                          <label htmlFor="oauth-callback" className="text-sm/6 text-muted-foreground">
                            {t("agent_oauth_callback_help")}
                          </label>
                          <div className="flex flex-wrap items-center gap-2">
                            <Input id="oauth-callback" autoComplete="off" spellCheck={false}
                              aria-invalid={!!callbackError} aria-describedby={callbackError ? "oauth-callback-error" : undefined}
                              value={oauthCallbackInput} onChange={(e) => {
                                setOauthCallbackInput(e.target.value);
                                setCallbackError(null);
                              }}
                              placeholder={t(isCodexOAuth ? "agent_oauth_url_placeholder" : "agent_oauth_callback_placeholder")}
                              disabled={!authorization || oauthBusy} className="min-w-0 flex-1 basis-48" />
                            <Button disabled={!authorization || oauthBusy || !callbackReady} onClick={() => void handleCompleteOAuthCallback()}>
                              {oauthBusy && <Loader2 aria-hidden className="motion-safe:animate-spin" />}
                              {t("agent_oauth_submit_callback")}
                            </Button>
                          </div>
                          <div className="min-h-4">
                            {callbackError && <p id="oauth-callback-error" role="alert" className="text-xs text-destructive">{callbackError}</p>}
                          </div>
                        </div>
                      )}
                    </div>
                  )}
                </>
              )}

              {mode === "edit" && (
                <p className="text-sm text-muted-foreground">
                  {t("agent_engine_override_label")} · {isLocalAcp ? "ACP" : isAntigravity ? "Antigravity" : isCodexOAuth ? "Codex" : "Claude Code"}
                </p>
              )}
              <AgentChoice label={t("agent_reasoning_effort_label")} value={form.effort ?? ""}
                items={[
                  ...(mode === "edit" ? [{ value: "", label: t("default_label") }] : []),
                  ...ALL_REASONING_EFFORTS.map(value => ({ value, label: t(`pm_cap_reasoning_effort_${value}`) })),
                ]}
                onChange={id => form.setEffort(ALL_REASONING_EFFORTS.find(value => value === id) ?? null)} />
              <Field label={t("display_name")} htmlFor="cred-name">
                <Input
                  id="cred-name"
                  value={form.displayName}
                  onChange={(e) => form.setDisplayName(e.target.value)}
                  placeholder={
                    isLocalAcp
                      ? t("acp_local_name_placeholder")
                      : isCodexOAuth
                        ? detectedAccount?.account_label
                          ? `Codex (${detectedAccount.account_label})`
                          : t("agent_oauth_codex_name_placeholder")
                        : isAntigravity
                          ? detectedAccount?.account_label
                            ? `Antigravity (${detectedAccount.account_label})`
                            : t("agent_oauth_antigravity_name_placeholder")
                          : detectedAccount?.account_label
                            ? `Claude (${detectedAccount.account_label})`
                            : t("agent_oauth_name_placeholder")
                  }
                />
              </Field>

              <ModelChoices form={form} probe={oauthProbe} />

            </div>

            {submitError && (
              <p role="alert" className="text-sm text-destructive">
                {submitError}
              </p>
            )}
          </div>
        </DialogBody>
        <DialogFooter>
          <Button variant="outline" onClick={cancel} disabled={submitting}>
            {t("common:cancel")}
          </Button>
          <Button onClick={() => void handleSubmit()} disabled={submitDisabled}>
            {submitting && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
            {mode === "edit" ? t("common:save") : t("common:add")}
          </Button>
        </DialogFooter>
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
  const defaults = [...new Set(["", form.model, ...form.models])];
  const add = () => {
    const id = draft.trim();
    if (!id) return;
    if (!form.models.includes(id)) form.setModels([...form.models, id]);
    setDraft("");
  };
  return (
    <>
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
                  if (selected && form.model === id) form.setModel("");
                }}>
                {selected && <CheckCircle aria-hidden />}<span className="truncate">{id}</span>
              </Button>
            );
          })}
        </div>
      </Field>
      <AgentChoice label={t("default_model")} value={form.model} onChange={form.setModel}
        items={defaults.map((value) => ({ value, label: value || t("agent_cli_default") }))} />
    </>
  );
}
