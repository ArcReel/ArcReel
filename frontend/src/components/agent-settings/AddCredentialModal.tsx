import { CheckCircle, Loader2, RefreshCw, Terminal, UserCheck } from "lucide-react";
import { useCallback, useEffect, useEffectEvent, useMemo, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { API, ApiRequestError } from "@/api";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { useCredentialForm } from "@/hooks/useCredentialForm";
import type {
  AgentAuthMode,
  CreateAgentConnectionRequest,
  EngineAuthProbe,
  OAuthLoginStart,
} from "@/types/agent/agent-connection";
import { errMsg } from "@/utils/async";

import { ACP_CUSTOM_PRESET_ID, AcpLocalCommandEditor } from "./AcpLocalCommandEditor";

const ANTIGRAVITY_PRESET_ID = "antigravity";
type OAuthEngineChoice = "claude_code" | "codex" | "antigravity";

function engineDisplayName(engineKind: string, t: (key: string) => string): string {
  if (engineKind === "claude_code") return t("agent_engine_name_claude_code");
  if (engineKind === "codex") return t("agent_engine_name_codex");
  return engineKind;
}

function initialOAuthChoice(initial?: Partial<CreateAgentConnectionRequest>): OAuthEngineChoice {
  if (initial?.engine_kind === "codex") return "codex";
  if (initial?.engine_kind === "acp") return "antigravity";
  return "claude_code";
}

interface Props {
  open: boolean;
  mode?: "create" | "edit";
  initial?: Partial<CreateAgentConnectionRequest>;
  onSubmit: (req: CreateAgentConnectionRequest) => Promise<void>;
  onClose: () => void;
}

export function AddCredentialModal({
  open,
  mode = "create",
  initial,
  onSubmit,
  onClose,
}: Props) {
  const { t } = useTranslation("dashboard");
  const form = useCredentialForm(initial);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);

  const [oauthProbe, setOauthProbe] = useState<EngineAuthProbe | null>(null);
  const [oauthProbeError, setOauthProbeError] = useState<string | null>(null);
  const [probingOAuth, setProbingOAuth] = useState(false);
  const [oauthLogin, setOauthLogin] = useState<OAuthLoginStart | null>(null);
  const [oauthCallbackInput, setOauthCallbackInput] = useState("");
  const [busyLoginOperation, setBusyLoginOperation] = useState<number | null>(null);
  const [oauthChoice, setOauthChoice] = useState<OAuthEngineChoice>(() => initialOAuthChoice(initial));
  const oauthBusy = busyLoginOperation !== null;

  const loginOperation = useRef(0);
  const probeController = useRef<AbortController | null>(null);

  const isLocalAcp = form.authMode === "local_acp";
  const isAntigravity = !isLocalAcp && oauthChoice === "antigravity";
  const isCodexOAuth = !isLocalAcp && oauthChoice === "codex";
  const activeOAuthEngine = oauthChoice === "claude_code" ? "claude_code" : oauthChoice === "codex" ? "codex" : "acp";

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

  const submitLoginAction = async (request: () => Promise<OAuthLoginStart>) => {
    const operation = ++loginOperation.current;
    setBusyLoginOperation(operation);
    setSubmitError(null);
    setOauthProbeError(null);
    try {
      const result = await request();
      if (operation === loginOperation.current) applyLoginResult(result);
    } catch (err) {
      if (operation === loginOperation.current) setSubmitError(errMsg(err));
    } finally {
      setBusyLoginOperation((current) => (current === operation ? null : current));
    }
  };

  const handleStartOAuth = (loginMode: "browser" | "remote_callback") => {
    setOauthLogin(null);
    setOauthCallbackInput("");
    return submitLoginAction(() => API.startAgentOAuthLogin({ ...oauthScope, mode: loginMode }));
  };

  const handleCompleteOAuthCallback = () => {
    const input = oauthCallbackInput.trim();
    if (!oauthLogin || !input) return;
    return submitLoginAction(() =>
      API.completeAgentOAuthCallback(oauthLogin.login_id, {
        engine_kind: oauthLogin.engine_kind,
        ...(/^https?:\/\//i.test(input) ? { callback_url: input } : { code: input }),
      }),
    );
  };

  const completedLogin = oauthLogin?.status === "completed" ? oauthLogin : null;
  const detectedAccount = oauthProbe ? (oauthProbe.logged_in ? oauthProbe : null) : completedLogin;
  const account = completedLogin ? detectedAccount : detectedAccount ?? initial;
  const accountChanged = (["account_ref", "account_label", "plan_tier"] as const).some(
    (key) => (account?.[key] ?? null) !== (initial?.[key] ?? null),
  );

  const resetOAuthState = () => {
    loginOperation.current += 1;
    probeController.current?.abort();
    setOauthLogin(null);
    setOauthCallbackInput("");
    setBusyLoginOperation(null);
    setOauthProbe(null);
    setOauthProbeError(null);
    setProbingOAuth(false);
    setSubmitError(null);
  };

  const handleAuthModeChange = (nextMode: AgentAuthMode) => {
    if (nextMode === form.authMode) return;
    resetOAuthState();
    form.setAuthMode(nextMode);
    if (nextMode === "local_acp") {
      form.setPresetId(ACP_CUSTOM_PRESET_ID);
    } else {
      setOauthChoice("claude_code");
      form.setEngineKind("claude_code");
      form.setPresetId("");
    }
  };

  const handleOAuthChoiceChange = (nextChoice: OAuthEngineChoice) => {
    if (nextChoice === oauthChoice) return;
    resetOAuthState();
    setOauthChoice(nextChoice);
    if (nextChoice === "antigravity") {
      form.setEngineKind("acp");
      form.setPresetId(ANTIGRAVITY_PRESET_ID);
    } else {
      form.setEngineKind(nextChoice);
      form.setPresetId("");
    }
  };

  const handleSubmit = async () => {
    setSubmitting(true);
    setSubmitError(null);
    try {
      const req = form.buildRequest();
      if (isLocalAcp) {
        await onSubmit({
          ...req,
          auth_mode: "local_acp",
          engine_kind: "acp",
          preset_id: form.presetId || ACP_CUSTOM_PRESET_ID,
          cli_path: form.cliPath.trim(),
          cli_args: form.cliArgs,
        });
      } else {
        await onSubmit({
          ...req,
          auth_mode: "oauth",
          engine_kind: activeOAuthEngine,
          preset_id: isAntigravity ? ANTIGRAVITY_PRESET_ID : undefined,
          cli_path: undefined,
          cli_args: undefined,
          account_ref: account?.account_ref,
          account_label: account?.account_label,
          plan_tier: account?.plan_tier,
        });
      }
      onClose();
    } catch (err) {
      setSubmitError(errMsg(err));
    } finally {
      setSubmitting(false);
    }
  };

  const submitDisabled = isLocalAcp
    ? submitting || !form.cliPath.trim() || (mode === "edit" && !form.isDirty(initial))
    : submitting ||
      oauthBusy ||
      Boolean(pendingLoginId) ||
      Boolean(oauthProbeError && !detectedAccount) ||
      Boolean(completedLogin && !account?.account_ref && !account?.account_label) ||
      (mode === "create" && (probingOAuth || !detectedAccount)) ||
      (mode === "edit" && !form.isDirty(initial) && !accountChanged);

  const closeUnlessSubmitting = (nextOpen: boolean) => {
    if (!nextOpen && !submitting) onClose();
  };

  return (
    <Dialog open={open} onOpenChange={closeUnlessSubmitting}>
      <DialogContent size="lg">
        <DialogHeader>
          <DialogTitle>{mode === "edit" ? t("edit_credential_title") : t("add_credential")}</DialogTitle>
          <DialogDescription>{t("agent_provider_dialog_desc")}</DialogDescription>
        </DialogHeader>
        <DialogBody>
          <div className="flex flex-col gap-5">
            {mode === "create" && (
              <div className="flex flex-col gap-1.5">
                <span className="text-sm font-medium">{t("agent_auth_mode_label")}</span>
                <ToggleGroup
                  variant="outline"
                  value={[form.authMode]}
                  onValueChange={(next: string[]) => {
                    const chosen = next[0];
                    if (chosen === "oauth" || chosen === "local_acp") {
                      handleAuthModeChange(chosen);
                    }
                  }}
                  spacing={1.5}
                  className="grid w-full grid-cols-2"
                >
                  <ToggleGroupItem value="oauth" data-testid="auth-mode-oauth" className="justify-start">
                    <UserCheck aria-hidden className="size-4" />
                    <span>{t("agent_auth_mode_oauth")}</span>
                  </ToggleGroupItem>
                  <ToggleGroupItem value="local_acp" data-testid="auth-mode-local-acp" className="justify-start">
                    <Terminal aria-hidden className="size-4" />
                    <span>{t("agent_auth_mode_local_acp")}</span>
                  </ToggleGroupItem>
                </ToggleGroup>
              </div>
            )}

            <div className="flex flex-col gap-4 rounded-lg border border-border bg-muted/30 p-4">
              {!isLocalAcp && mode === "create" && (
                <div className="flex flex-col gap-1.5">
                  <span className="text-sm font-medium">{t("agent_subscription_engine_label")}</span>
                  <ToggleGroup
                    variant="outline"
                    value={[oauthChoice]}
                    onValueChange={(next: string[]) => {
                      const chosen = next[0];
                      if (chosen === "claude_code" || chosen === "codex" || chosen === "antigravity") {
                        handleOAuthChoiceChange(chosen);
                      }
                    }}
                    spacing={1.5}
                    className="grid w-full grid-cols-3"
                  >
                    <ToggleGroupItem value="claude_code" data-testid="oauth-engine-claude">
                      <span className="truncate">{engineDisplayName("claude_code", t)}</span>
                    </ToggleGroupItem>
                    <ToggleGroupItem value="codex" data-testid="oauth-engine-codex">
                      <span className="truncate">{engineDisplayName("codex", t)}</span>
                    </ToggleGroupItem>
                    <ToggleGroupItem value="antigravity" data-testid="oauth-engine-antigravity">
                      <span className="truncate">{t("agent_engine_antigravity_option")}</span>
                    </ToggleGroupItem>
                  </ToggleGroup>
                </div>
              )}

              {isLocalAcp ? (
                <AcpLocalCommandEditor
                  mode={mode}
                  presetId={form.presetId || ACP_CUSTOM_PRESET_ID}
                  cliPath={form.cliPath}
                  cliArgs={form.cliArgs}
                  onSelectPreset={(entry) => {
                    if (entry === null) {
                      form.setPresetId(ACP_CUSTOM_PRESET_ID);
                      form.setCliPath("");
                      form.setCliArgs([]);
                    } else {
                      form.setPresetId(entry.entry_id);
                      form.setCliPath(entry.command);
                      form.setCliArgs([...entry.args]);
                      if (!form.displayName.trim()) {
                        form.setDisplayName(entry.display_name);
                      }
                    }
                  }}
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

                  {detectedAccount ? (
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
                  ) : (
                    <div className="flex flex-col gap-2">
                      {oauthProbeError ? (
                        <p role="alert" className="text-xs text-destructive">
                          {oauthProbeError}
                        </p>
                      ) : (
                        <p className="text-xs text-muted-foreground">
                          {oauthProbe && !oauthProbe.cli_installed
                            ? t(
                                isCodexOAuth
                                  ? "agent_oauth_codex_cli_missing"
                                  : isAntigravity
                                    ? "agent_oauth_antigravity_cli_missing"
                                    : "agent_oauth_cli_missing",
                              )
                            : t(
                                isCodexOAuth
                                  ? "agent_oauth_codex_not_logged_in"
                                  : isAntigravity
                                    ? "agent_oauth_antigravity_not_logged_in"
                                    : "agent_oauth_not_logged_in",
                              )}
                        </p>
                      )}
                      <div className="flex flex-wrap gap-2">
                        <Button
                          type="button"
                          size="xs"
                          variant="outline"
                          disabled={oauthBusy}
                          onClick={() => void handleStartOAuth("browser")}
                        >
                          {t("agent_oauth_login_browser")}
                        </Button>
                        <Button
                          type="button"
                          size="xs"
                          variant="outline"
                          disabled={oauthBusy}
                          onClick={() => void handleStartOAuth("remote_callback")}
                        >
                          {t("agent_oauth_login_remote")}
                        </Button>
                      </div>
                    </div>
                  )}

                  {oauthLogin && oauthLogin.status === "pending" && (
                    <div className="flex flex-col gap-2 rounded-md border border-border bg-card p-3 text-xs">
                      {oauthLogin.user_code && (
                        <p className="text-muted-foreground">
                          {t("agent_oauth_device_code_hint", { code: oauthLogin.user_code })}
                        </p>
                      )}
                      {oauthLogin.authorize_url && (
                        <div className="flex flex-col gap-1">
                          <span className="font-medium">{t("agent_oauth_open_url_hint")}</span>
                          <a
                            href={oauthLogin.authorize_url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="break-all font-mono text-primary underline-offset-4 hover:underline"
                          >
                            {oauthLogin.authorize_url}
                          </a>
                        </div>
                      )}
                      <div className="flex items-center gap-2">
                        <Input
                          mono
                          value={oauthCallbackInput}
                          onChange={(e) => setOauthCallbackInput(e.target.value)}
                          placeholder={t("agent_oauth_callback_placeholder")}
                          disabled={oauthBusy}
                          className="h-8 flex-1"
                        />
                        <Button
                          type="button"
                          size="xs"
                          disabled={oauthBusy || !oauthCallbackInput.trim()}
                          onClick={() => void handleCompleteOAuthCallback()}
                        >
                          {t("agent_oauth_submit_callback")}
                        </Button>
                      </div>
                    </div>
                  )}
                </>
              )}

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

              <Field label={t("default_model")} htmlFor="cred-model">
                <Input
                  id="cred-model"
                  mono
                  value={form.model}
                  onChange={(e) => form.setModel(e.target.value)}
                  placeholder={t("agent_switch_model_placeholder")}
                />
              </Field>
            </div>

            {submitError && (
              <p role="alert" className="text-sm text-destructive">
                {submitError}
              </p>
            )}
          </div>
        </DialogBody>
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={submitting}>
            {t("common:cancel")}
          </Button>
          <Button onClick={() => void handleSubmit()} disabled={submitDisabled}>
            {submitting && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
            {mode === "edit" ? t("common:save") : t("common:add")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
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
