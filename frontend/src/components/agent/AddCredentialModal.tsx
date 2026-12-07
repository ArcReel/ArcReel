import {
  CheckCircle,
  Download,
  ExternalLink,
  KeyRound,
  Loader2,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Star,
  UserCheck,
} from "lucide-react";
import { useCallback, useEffect, useEffectEvent, useMemo, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { API, ApiRequestError } from "@/api";
import { ProviderPolicyNotice } from "@/components/shared/ProviderPolicyNotice";
import { AGENT_PRESET_POLICY_NOTICES } from "@/components/shared/providerPolicyNotices";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { useCredentialForm } from "@/hooks/useCredentialForm";
import { useAppStore } from "@/stores/app-store";
import type {
  AgentWireProtocol,
  CreateAgentConnectionRequest,
  EngineAuthProbe,
  OAuthLoginStart,
  PresetProvider,
  ProtocolRoute,
  TestConnectionResponse,
} from "@/types/agent-connection";
import type { CustomProviderInfo } from "@/types/custom-provider";
import {
  anthropicMessagesUrl,
  hasUnsupportedUrlComponents,
  normalizeAnthropicBaseUrl,
} from "@/utils/anthropic-url";
import { errMsg } from "@/utils/async";

import { ACP_CUSTOM_PRESET_ID, AcpLocalCommandEditor } from "./AcpLocalCommandEditor";
import { ModelIdField } from "./ModelIdField";
import { PresetIcon } from "./PresetIcon";
import { TestResultPanel } from "./TestResultPanel";

const ANTHROPIC_OFFICIAL_PRESET_ID = "anthropic-official";
const ANTIGRAVITY_PRESET_ID = "antigravity";
type SubscriptionEngineChoice = "claude_code" | "codex" | "antigravity" | "acp_local";

const PROTOCOL_BASE_URL_PLACEHOLDERS: Record<AgentWireProtocol, string> = {
  anthropic: "https://api.example.com",
  openai_responses: "https://api.openai.com/v1",
  openai_chat: "https://api.openai.com/v1",
  gemini: "https://generativelanguage.googleapis.com/v1beta",
};

function engineDisplayName(engineKind: string, t: (key: string) => string): string {
  if (engineKind === "claude_code") return t("agent_engine_name_claude_code");
  if (engineKind === "codex") return t("agent_engine_name_codex");
  if (engineKind === "pi") return t("agent_engine_name_pi");
  return engineKind;
}

function initialSubscriptionChoice(initial?: Partial<CreateAgentConnectionRequest>): SubscriptionEngineChoice {
  if (initial?.engine_kind === "codex") {
    return "codex";
  }
  if (initial?.engine_kind === "acp") {
    if (
      initial.preset_id === ACP_CUSTOM_PRESET_ID ||
      (initial.preset_id && initial.preset_id !== ANTIGRAVITY_PRESET_ID) ||
      (initial.cli_args && initial.cli_args.length > 0)
    ) {
      return "acp_local";
    }
    return "antigravity";
  }
  return "claude_code";
}
interface Props {
  open: boolean;
  mode?: "create" | "edit";
  presets: PresetProvider[];
  customSentinelId: string;
  initial?: Partial<CreateAgentConnectionRequest>;
  onSubmit: (req: CreateAgentConnectionRequest) => Promise<void>;
  onClose: () => void;
}

export function AddCredentialModal({
  open,
  mode = "create",
  presets,
  customSentinelId,
  initial,
  onSubmit,
  onClose,
}: Props) {
  const { t } = useTranslation("dashboard");
  const form = useCredentialForm(initial, customSentinelId, presets);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [modelOptions, setModelOptions] = useState<string[]>([]);
  const [discovering, setDiscovering] = useState(false);
  const [discoverError, setDiscoverError] = useState<string | null>(null);
  const [advancedOpen, setAdvancedOpen] = useState(
    mode === "edit" &&
      Boolean(
        initial?.haiku_model || initial?.sonnet_model || initial?.opus_model || initial?.subagent_model,
      ),
  );
  const [routes, setRoutes] = useState<ProtocolRoute[] | null>(null);
  const [providers, setProviders] = useState<CustomProviderInfo[]>([]);
  const [importSource, setImportSource] = useState<CustomProviderInfo | null>(null);

  const draftTestOperation = useRef(0);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<TestConnectionResponse | null>(null);

  const [oauthProbe, setOauthProbe] = useState<EngineAuthProbe | null>(null);
  const [oauthProbeError, setOauthProbeError] = useState<string | null>(null);
  const [probingOAuth, setProbingOAuth] = useState(false);
  const [oauthLogin, setOauthLogin] = useState<OAuthLoginStart | null>(null);
  const [oauthCallbackInput, setOauthCallbackInput] = useState("");
  const [busyLoginOperation, setBusyLoginOperation] = useState<number | null>(null);
  const [subscriptionChoice, setSubscriptionChoice] = useState<SubscriptionEngineChoice>(() =>
    initialSubscriptionChoice(initial),
  );
  const oauthBusy = busyLoginOperation !== null;

  const sessionRef = useRef(0);
  const loginOperation = useRef(0);

  const probeController = useRef<AbortController | null>(null);
  const activeSubEngine =
    subscriptionChoice === "claude_code"
      ? "claude_code"
      : subscriptionChoice === "codex"
        ? "codex"
        : "acp";
  const isLocalAcp = form.authMode === "subscription" && subscriptionChoice === "acp_local";
  const isAntigravity = form.authMode === "subscription" && subscriptionChoice === "antigravity";
  const isCodexSubscription = form.authMode === "subscription" && subscriptionChoice === "codex";
  const oauthScope = useMemo(() => ({
    engine_kind: activeSubEngine,
    state_dir: initial?.state_dir ?? undefined,
    cli_path: initial?.cli_path ?? undefined,
  }), [activeSubEngine, initial?.state_dir, initial?.cli_path]);

  const runOAuthProbe = useCallback(async (options?: { preserveCompletedLogin?: boolean }) => {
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
  }, [oauthScope]);

  useEffect(() => {
    if (!open || mode !== "create") return;
    let cancelled = false;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 打开 modal 重置可选导入列表
    setProviders([]);
    void (async () => {
      try {
        const res = await API.listCustomProviders();
        if (!cancelled) {
          setProviders(res.providers.filter((p) => p.api_key_masked));
        }
      } catch {
        return;
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [open, mode]);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    API.listAgentProtocols({ signal: controller.signal }).then((res) => {
      if (!controller.signal.aborted) setRoutes(res.protocols);
    }).catch(() => {});
    return () => controller.abort();
  }, [open]);

  useEffect(() => {
    if (!open || mode !== "create" || subscriptionChoice === "acp_local") return;
    let cancelled = false;
    void Promise.resolve().then(() => {
      if (!cancelled) void runOAuthProbe();
    });
    return () => {
      cancelled = true;
    };
  }, [open, mode, subscriptionChoice, runOAuthProbe]);

  useEffect(
    () => () => {
      sessionRef.current += 1;
      draftTestOperation.current += 1;
      loginOperation.current += 1;
      probeController.current?.abort();
    },
    [open],
  );

  const isSubscription = form.authMode === "subscription";
  const isAnthropicApiKey = form.authMode === "api_key" && form.protocol === "anthropic";

  const selected: PresetProvider | null = useMemo(() => {
    if (!isAnthropicApiKey || form.presetId === customSentinelId) return null;
    return presets.find((p) => p.id === form.presetId) ?? null;
  }, [isAnthropicApiKey, form.presetId, presets, customSentinelId]);
  const presetPolicyNotice = selected ? AGENT_PRESET_POLICY_NOTICES[selected.id] : undefined;

  const availableModels = modelOptions.length > 0 ? modelOptions : (selected?.suggested_models ?? []);

  const baseUrlRejected = isAnthropicApiKey && hasUnsupportedUrlComponents(form.baseUrl);
  const messagesUrlPreview =
    isAnthropicApiKey && form.baseUrl.trim() ? anthropicMessagesUrl(form.baseUrl) : "";

  const invalidateDraftTest = () => {
    draftTestOperation.current += 1;
    setTesting(false);
    setTestResult(null);
  };
  const invalidateDiscoveredModels = () => {
    setModelOptions([]);
    setDiscoverError(null);
  };

  const handlePresetClick = (id: string) => {
    if (id === form.presetId && !importSource) return;
    setImportSource(null);
    form.setPreset(id);
    invalidateDiscoveredModels();
    invalidateDraftTest();
  };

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
    if (!open || !isSubscription || oauthBusy || !pendingLoginId || !loginEngine) return;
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
  }, [open, isSubscription, oauthBusy, pendingLoginId, loginEngine]);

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
      setBusyLoginOperation((current) => current === operation ? null : current);
    }
  };

  const handleStartOAuth = (mode: "browser" | "remote_callback") => {
    setOauthLogin(null);
    setOauthCallbackInput("");
    return submitLoginAction(() => API.startAgentOAuthLogin({ ...oauthScope, mode }));
  };

  const handleCompleteOAuthCallback = () => {
    const input = oauthCallbackInput.trim();
    if (!oauthLogin || !input) return;
    return submitLoginAction(() => API.completeAgentOAuthCallback(oauthLogin.login_id, {
      engine_kind: oauthLogin.engine_kind,
      ...(/^https?:\/\//i.test(input) ? { callback_url: input } : { code: input }),
    }));
  };

  const handleDiscover = async () => {
    if (baseUrlRejected) {
      setDiscoverError(t("base_url_unsupported_components"));
      return;
    }
    const session = sessionRef.current;
    setDiscovering(true);
    setDiscoverError(null);
    try {
      const typedBase = form.baseUrl.trim();
      const isPresetDefault =
        form.presetId !== customSentinelId &&
        normalizeAnthropicBaseUrl(typedBase) === normalizeAnthropicBaseUrl(selected?.messages_url ?? "");
      const discoverBase =
        typedBase && !isPresetDefault
          ? typedBase
          : form.presetId === customSentinelId
            ? ""
            : selected?.discovery_url || selected?.messages_url || "";
      if (!discoverBase) {
        if (session === sessionRef.current) setDiscoverError(t("discover_no_base"));
        return;
      }
      if (!form.apiKey.trim()) {
        if (session === sessionRef.current) setDiscoverError(t("discover_api_key_required"));
        return;
      }
      const res = await API.discoverAnthropicModels({
        base_url: discoverBase,
        api_key: form.apiKey,
      });
      if (session !== sessionRef.current) return;
      setModelOptions(res.models.map((m) => m.model_id));
      const toast = useAppStore.getState().pushToast;
      if (res.models.length === 0) {
        toast(t("discover_no_models"), "warning");
      } else {
        toast(t("discover_models_success", { count: res.models.length }), "success");
      }
    } catch (err) {
      if (session === sessionRef.current) setDiscoverError(errMsg(err));
    } finally {
      if (session === sessionRef.current) setDiscovering(false);
    }
  };

  const handleImportProvider = (provider: CustomProviderInfo) => {
    form.setPreset(customSentinelId);
    form.setApiKey("");
    form.setBaseUrl(provider.base_url);
    if (!form.displayName.trim()) {
      form.setDisplayName(provider.display_name);
    }
    setImportSource(provider);
    invalidateDiscoveredModels();
    invalidateDraftTest();
    useAppStore
      .getState()
      .pushToast(t("import_provider_success", { name: provider.display_name }), "success");
  };

  const handleManualKeyEntry = () => {
    setImportSource(null);
    invalidateDiscoveredModels();
    invalidateDraftTest();
  };

  const handleTest = async () => {
    if (baseUrlRejected) {
      setSubmitError(t("base_url_unsupported_components"));
      return;
    }
    const operation = ++draftTestOperation.current;
    setSubmitError(null);
    setTesting(true);
    setTestResult(null);
    const submitBaseUrl = form.baseUrl.trim() || undefined;
    try {
      const res = await API.testAgentConnectionDraft({
        protocol: form.protocol,
        preset_id: isAnthropicApiKey ? form.presetId : undefined,
        base_url: submitBaseUrl,
        api_key: form.apiKey,
        model: form.model || undefined,
      });
      if (operation !== draftTestOperation.current) return;
      setTestResult(res);
    } catch (err) {
      if (operation === draftTestOperation.current) {
        useAppStore.getState().pushToast(errMsg(err), "error");
      }
    } finally {
      if (operation === draftTestOperation.current) setTesting(false);
    }
  };

  const completedLogin = oauthLogin?.status === "completed" ? oauthLogin : null;
  const detectedAccount = oauthProbe ? (oauthProbe.logged_in ? oauthProbe : null) : completedLogin;
  const account = completedLogin ? detectedAccount : detectedAccount ?? initial;
  const accountChanged = (["account_ref", "account_label", "plan_tier"] as const)
    .some((key) => (account?.[key] ?? null) !== (initial?.[key] ?? null));

  const handleSubscriptionChoiceChange = (nextChoice: SubscriptionEngineChoice) => {
    if (nextChoice === subscriptionChoice) return;
    loginOperation.current += 1;
    probeController.current?.abort();
    setOauthLogin(null);
    setOauthCallbackInput("");
    setBusyLoginOperation(null);
    setOauthProbe(null);
    setOauthProbeError(null);
    setProbingOAuth(false);
    setSubmitError(null);
    setSubscriptionChoice(nextChoice);
    if (nextChoice === "claude_code" || nextChoice === "codex") {
      form.setEngineKind(nextChoice);
      form.setSubscriptionPresetId(customSentinelId);
      form.setCliPath("");
      form.setCliArgs([]);
    } else if (nextChoice === "antigravity") {
      form.setEngineKind("acp");
      form.setSubscriptionPresetId(ANTIGRAVITY_PRESET_ID);
      form.setCliPath("");
      form.setCliArgs([]);
    } else {
      form.setEngineKind("acp");
      form.setSubscriptionPresetId(ACP_CUSTOM_PRESET_ID);
    }
  };

  const handleSubmit = async () => {
    if (baseUrlRejected) {
      setSubmitError(t("base_url_unsupported_components"));
      return;
    }
    setSubmitting(true);
    setSubmitError(null);
    try {
      const req = form.buildRequest();
      if (isSubscription) {
        if (isLocalAcp) {
          await onSubmit({
            ...req,
            engine_kind: "acp",
            preset_id: form.presetId || ACP_CUSTOM_PRESET_ID,
            cli_path: form.cliPath.trim(),
            cli_args: form.cliArgs,
          });
        } else {
          await onSubmit({
            ...req,
            engine_kind: activeSubEngine,
            preset_id: isAntigravity ? ANTIGRAVITY_PRESET_ID : undefined,
            cli_path: undefined,
            cli_args: undefined,
            account_ref: account?.account_ref,
            account_label: account?.account_label,
            plan_tier: account?.plan_tier,
          });
        }
      } else {
        const baseUrlOverride =
          importSource && form.baseUrl.trim() !== importSource.base_url ? req.base_url : undefined;
        await onSubmit(
          importSource
            ? {
                ...req,
                api_key: undefined,
                base_url: baseUrlOverride,
                from_custom_provider_id: importSource.id,
              }
            : req,
        );
      }
      onClose();
    } catch (err) {
      setSubmitError(errMsg(err));
    } finally {
      setSubmitting(false);
    }
  };

  const availableProtocols = routes?.filter((route) => route.available_engine_kinds.length > 0).map((route) => route.protocol)
    ?? ["anthropic"];
  const activeRoute = routes?.find((route) => route.protocol === form.protocol);
  const billingModeItems = useMemo(
    () => [
      { value: "metered", label: t("agent_billing_mode_metered") },
      { value: "subscription", label: t("agent_billing_mode_subscription") },
    ],
    [t],
  );
  const engineOverrideItems = useMemo(() => {
    const engines = activeRoute?.available_engine_kinds ?? [];
    return [
      { value: "__auto__", label: t("agent_engine_override_auto") },
      ...engines.map((kind) => ({
        value: kind,
        label: engineDisplayName(kind, t),
      })),
    ];
  }, [activeRoute, t]);
  const submitDisabled = isSubscription
    ? isLocalAcp
      ? submitting || !form.cliPath.trim() || (mode === "edit" && !form.isDirty(initial))
      : submitting || oauthBusy || Boolean(pendingLoginId)
        || Boolean(oauthProbeError && !detectedAccount)
        || Boolean(completedLogin && !account?.account_ref && !account?.account_label)
        || (mode === "create" && oauthProbe !== null && !detectedAccount)
        || (mode === "edit" && !form.isDirty(initial) && !accountChanged)
    : submitting ||
      (mode === "create" && !form.apiKey.trim() && !importSource) ||
      !form.baseUrl.trim() ||
      baseUrlRejected ||
      (mode === "create" && !availableProtocols.includes(form.protocol)) ||
      (form.billingMode === "metered" && form.multiplierInvalid) ||
      (mode === "edit" && !form.isDirty(initial));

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
                    const mode = next[0];
                    if ((mode !== "subscription" && mode !== "api_key") || mode === form.authMode) return;
                    loginOperation.current += 1;
                    setOauthLogin(null);
                    setOauthCallbackInput("");
                    setBusyLoginOperation(null);
                    setSubmitError(null);
                    invalidateDraftTest();
                    form.setAuthMode(mode);
                    if (mode === "api_key") {
                      probeController.current?.abort();
                      setOauthProbe(null);
                      setOauthProbeError(null);
                      setProbingOAuth(false);
                    } else if (probeController.current?.signal.aborted) {
                      void runOAuthProbe();
                    }
                  }}
                  spacing={1.5}
                  className="grid w-full grid-cols-2"
                >
                  <ToggleGroupItem value="subscription" data-testid="auth-mode-subscription" className="justify-start">
                    <UserCheck aria-hidden className="size-4" />
                    <span>{t("agent_auth_mode_subscription")}</span>
                  </ToggleGroupItem>
                  <ToggleGroupItem value="api_key" data-testid="auth-mode-api-key" className="justify-start">
                    <KeyRound aria-hidden className="size-4" />
                    <span>{t("agent_auth_mode_api_key")}</span>
                  </ToggleGroupItem>
                </ToggleGroup>
              </div>
            )}

            {isSubscription ? (
              <div className="flex flex-col gap-4 rounded-lg border border-border bg-muted/30 p-4">
                {mode === "create" && (
                  <div className="flex flex-col gap-1.5">
                    <span className="text-sm font-medium">{t("agent_subscription_engine_label")}</span>
                    <ToggleGroup
                      variant="outline"
                      value={[subscriptionChoice]}
                      onValueChange={(next: string[]) => {
                        const chosen = next[0];
                        if (
                          chosen === "claude_code" ||
                          chosen === "codex" ||
                          chosen === "antigravity" ||
                          chosen === "acp_local"
                        ) {
                          handleSubscriptionChoiceChange(chosen);
                        }
                      }}
                      spacing={1.5}
                      className="grid w-full grid-cols-2 @sm/page:grid-cols-4"
                    >
                      <ToggleGroupItem value="claude_code" data-testid="sub-engine-claude">
                        <span className="truncate">{engineDisplayName("claude_code", t)}</span>
                      </ToggleGroupItem>
                      <ToggleGroupItem value="codex" data-testid="oauth-engine-codex">
                        <span className="truncate">{engineDisplayName("codex", t)}</span>
                      </ToggleGroupItem>
                      <ToggleGroupItem value="antigravity" data-testid="sub-engine-antigravity">
                        <span className="truncate">{t("agent_engine_antigravity_option")}</span>
                      </ToggleGroupItem>
                      <ToggleGroupItem value="acp_local" data-testid="sub-engine-acp-local">
                        <span className="truncate">{t("agent_engine_acp_local_option")}</span>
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
                        form.setSubscriptionPresetId(ACP_CUSTOM_PRESET_ID);
                        form.setCliPath("");
                        form.setCliArgs([]);
                      } else {
                        form.setSubscriptionPresetId(entry.entry_id);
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
                            isCodexSubscription
                              ? "agent_oauth_codex_title"
                              : isAntigravity
                                ? "agent_oauth_antigravity_title"
                                : "agent_oauth_claude_title",
                          )}
                        </span>
                        <span className="text-xs text-muted-foreground">
                          {t(
                            isCodexSubscription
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
                              (isCodexSubscription ? "Codex" : isAntigravity ? "Antigravity" : "Claude"),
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
                                  isCodexSubscription
                                    ? "agent_oauth_codex_cli_missing"
                                    : isAntigravity
                                      ? "agent_oauth_antigravity_cli_missing"
                                      : "agent_oauth_cli_missing",
                                )
                              : t(
                                  isCodexSubscription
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
                        : isCodexSubscription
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
              </div>
            ) : (
              <>
                {mode === "create" && (
                  <div className="flex flex-col gap-1.5">
                    <span className="text-sm font-medium">{t("agent_wire_protocol_label")}</span>
                    <ToggleGroup
                      variant="outline"
                      value={[form.protocol]}
                      onValueChange={(next: string[]) => {
                        if (next[0]) {
                          form.setProtocol(next[0] as AgentWireProtocol);
                          invalidateDraftTest();
                          invalidateDiscoveredModels();
                        }
                      }}
                      spacing={1.5}
                      className="grid w-full grid-cols-2 @sm/page:grid-cols-4"
                    >
                      {availableProtocols.map((proto) => (
                        <ToggleGroupItem key={proto} value={proto} data-testid={`protocol-chip-${proto}`}>
                          <span className="truncate">{t(`agent_protocol_${proto}`)}</span>
                        </ToggleGroupItem>
                      ))}
                    </ToggleGroup>
                  </div>
                )}

                {isAnthropicApiKey && (
                  <div className="flex flex-col gap-2">
                    <div className="flex items-center justify-between gap-3">
                      <span id="cred-preset-label" className="text-sm font-medium">
                        {t("select_provider")}
                      </span>
                      {mode === "create" && providers.length > 0 && (
                        <DropdownMenu>
                          <DropdownMenuTrigger
                            render={<Button variant="outline" size="xs" data-testid="import-from-provider" />}
                          >
                            <Download aria-hidden data-icon="inline-start" />
                            {t("import_from_provider")}
                          </DropdownMenuTrigger>
                          <DropdownMenuContent align="end" className="w-64">
                            {providers.map((p) => (
                              <DropdownMenuItem
                                key={p.id}
                                onClick={() => handleImportProvider(p)}
                                data-testid="import-provider-option"
                              >
                                <span className="truncate">{p.display_name}</span>
                              </DropdownMenuItem>
                            ))}
                          </DropdownMenuContent>
                        </DropdownMenu>
                      )}
                    </div>
                    <ToggleGroup
                      aria-labelledby="cred-preset-label"
                      variant="outline"
                      value={[form.presetId]}
                      onValueChange={(next: string[]) => {
                        if (next[0]) handlePresetClick(next[0]);
                      }}
                      disabled={mode === "edit"}
                      spacing={1.5}
                      className="grid w-full grid-cols-3"
                    >
                      <ToggleGroupItem value={customSentinelId} data-testid="preset-chip" className="justify-start">
                        <span className="truncate">{t("custom_config")}</span>
                      </ToggleGroupItem>
                      {presets.map((p) => (
                        <ToggleGroupItem
                          key={p.id}
                          value={p.id}
                          data-testid="preset-chip"
                          className="min-w-0 justify-start"
                        >
                          {p.is_recommended && (
                            <Star
                              role="img"
                              aria-label={t("common:recommended")}
                              className="fill-current text-primary"
                            />
                          )}
                          <PresetIcon iconKey={p.icon_key} size={14} />
                          <span className="truncate">{p.display_name}</span>
                        </ToggleGroupItem>
                      ))}
                    </ToggleGroup>
                    {mode === "edit" && <p className="text-xs text-muted-foreground">{t("preset_locked_in_edit")}</p>}
                  </div>
                )}

                <Field label={t("display_name")} htmlFor="cred-name">
                  <Input id="cred-name" value={form.displayName} onChange={(e) => form.setDisplayName(e.target.value)} />
                </Field>

                <Field label={t("api_base_url")} htmlFor="cred-url">
                  <Input
                    id="cred-url"
                    type="url"
                    inputMode="url"
                    autoComplete="off"
                    spellCheck={false}
                    value={form.baseUrl}
                    onChange={(e) => {
                      form.setBaseUrl(e.target.value);
                      invalidateDiscoveredModels();
                      invalidateDraftTest();
                    }}
                    placeholder={PROTOCOL_BASE_URL_PLACEHOLDERS[form.protocol]}
                    aria-invalid={baseUrlRejected}
                    aria-describedby="cred-url-preview"
                  />
                  <p id="cred-url-preview" className="text-xs">
                    {baseUrlRejected ? (
                      <span className="text-warn">{t("base_url_unsupported_components")}</span>
                    ) : messagesUrlPreview ? (
                      <span className="text-muted-foreground">
                        {t("messages_url_preview_hint")}{" "}
                        <span className="font-mono break-all" translate="no">
                          {messagesUrlPreview}
                        </span>
                      </span>
                    ) : null}
                  </p>
                </Field>

                <Field
                  label={t("agent_auth_mode_api_key")}
                  htmlFor="cred-key"
                  trailing={
                    importSource ? (
                      <Button variant="link" size="xs" onClick={handleManualKeyEntry} data-testid="api-key-manual-entry">
                        {t("api_key_manual_entry")}
                      </Button>
                    ) : selected?.api_key_url ? (
                      <a
                        href={selected.api_key_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-1 text-xs text-primary underline-offset-4 hover:underline"
                      >
                        {t("get_api_key")}
                        <ExternalLink aria-hidden className="size-3" />
                      </a>
                    ) : null
                  }
                >
                  <Input
                    mono
                    id="cred-key"
                    type="password"
                    value={form.apiKey}
                    onChange={(e) => {
                      form.setApiKey(e.target.value);
                      invalidateDiscoveredModels();
                      invalidateDraftTest();
                    }}
                    disabled={importSource !== null}
                    autoComplete="off"
                    spellCheck={false}
                    placeholder={
                      importSource
                        ? t("api_key_from_provider_hint", { name: importSource.display_name })
                        : mode === "edit"
                          ? t("api_key_unchanged_hint")
                          : undefined
                    }
                    aria-describedby={importSource ? "cred-key-import-note" : undefined}
                  />
                  {importSource && (
                    <p id="cred-key-import-note" className="text-xs text-muted-foreground">
                      {t("api_key_from_provider_note")}
                    </p>
                  )}
                </Field>

                <Field label={t("agent_billing_mode_label")} htmlFor="cred-billing-mode">
                  <Select
                    items={billingModeItems}
                    value={form.billingMode}
                    onValueChange={(next) => {
                      if (next === "metered" || next === "subscription") {
                        form.setBillingMode(next);
                      }
                    }}
                  >
                    <SelectTrigger id="cred-billing-mode" size="sm" data-testid="billing-mode-select">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {billingModeItems.map((item) => (
                        <SelectItem key={item.value} value={item.value}>
                          {item.label}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <p className="text-xs text-muted-foreground">{t("agent_billing_mode_hint")}</p>
                </Field>

                <Field
                  label={t("default_model")}
                  htmlFor="cred-model"
                  trailing={
                    isAnthropicApiKey ? (
                      <Button
                        variant="ghost"
                        size="xs"
                        onClick={() => void handleDiscover()}
                        disabled={discovering || importSource !== null}
                      >
                        {discovering ? (
                          <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />
                        ) : (
                          <Search aria-hidden data-icon="inline-start" />
                        )}
                        {discovering ? t("discovering_models") : t("discover_models")}
                      </Button>
                    ) : null
                  }
                >
                  <ModelIdField
                    id="cred-model"
                    value={form.model}
                    onChange={(v) => {
                      form.setModel(v);
                      invalidateDraftTest();
                    }}
                    options={availableModels}
                    placeholder={selected?.default_model || ""}
                    aria-describedby={discoverError ? "cred-model-error" : undefined}
                  />
                  {discoverError && (
                    <p id="cred-model-error" className="text-xs text-warn">
                      {discoverError}
                    </p>
                  )}
                </Field>

                <div className="rounded-lg border border-border p-1">
                  <Collapsible open={advancedOpen} onOpenChange={setAdvancedOpen}>
                    <CollapsibleTrigger render={<Button variant="ghost" className="w-full justify-start" />}>
                      <SlidersHorizontal aria-hidden data-icon="inline-start" className="text-muted-foreground" />
                      {t("advanced_model_routing")}
                    </CollapsibleTrigger>
                    <CollapsibleContent>
                      <div className="flex flex-col gap-4 px-3 pt-2 pb-3">
                        {isAnthropicApiKey && (
                          <>
                            <p className="text-xs text-muted-foreground">
                              {t(
                                form.presetId === ANTHROPIC_OFFICIAL_PRESET_ID
                                  ? "model_routing_hint_official"
                                  : "model_routing_hint",
                              )}
                            </p>
                            <RoutingField
                              id="cred-haiku"
                              label={t("haiku_model")}
                              desc={t("haiku_desc")}
                              envVar="ANTHROPIC_DEFAULT_HAIKU_MODEL"
                              value={form.haikuModel}
                              onChange={form.setHaikuModel}
                              options={availableModels}
                            />
                            <RoutingField
                              id="cred-sonnet"
                              label={t("sonnet_model")}
                              desc={t("sonnet_desc")}
                              envVar="ANTHROPIC_DEFAULT_SONNET_MODEL"
                              value={form.sonnetModel}
                              onChange={form.setSonnetModel}
                              options={availableModels}
                            />
                            <RoutingField
                              id="cred-opus"
                              label={t("opus_model")}
                              desc={t("opus_desc")}
                              envVar="ANTHROPIC_DEFAULT_OPUS_MODEL"
                              value={form.opusModel}
                              onChange={form.setOpusModel}
                              options={availableModels}
                            />
                            <RoutingField
                              id="cred-subagent"
                              label={t("subagent_model")}
                              desc={t("subagent_desc")}
                              envVar="CLAUDE_CODE_SUBAGENT_MODEL"
                              value={form.subagentModel}
                              onChange={form.setSubagentModel}
                              options={availableModels}
                            />
                          </>
                        )}
                        <Field label={t("agent_engine_override_label")} htmlFor="cred-engine-override">
                          <Select
                            items={engineOverrideItems}
                            value={form.engineKind || "__auto__"}
                            onValueChange={(val) => form.setEngineKind(val === "__auto__" || !val ? "" : val)}
                          >
                            <SelectTrigger id="cred-engine-override" size="sm" data-testid="engine-override-select">
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent>
                              {engineOverrideItems.map((item) => (
                                <SelectItem key={item.value} value={item.value}>
                                  {item.label}
                                </SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                        </Field>
                      </div>
                    </CollapsibleContent>
                  </Collapsible>
                </div>

                {form.billingMode === "metered" && (
                  <Field label={t("cred_multiplier_label")} htmlFor="cred-multiplier">
                    <Input
                      id="cred-multiplier"
                      inputMode="decimal"
                      autoComplete="off"
                      className="w-32"
                      value={form.multiplierText}
                      onChange={(e) => form.setMultiplierText(e.target.value)}
                      aria-invalid={form.multiplierInvalid}
                      aria-describedby="cred-multiplier-hint"
                    />
                    <p
                      id="cred-multiplier-hint"
                      className={form.multiplierInvalid ? "text-xs text-warn" : "text-xs text-muted-foreground"}
                    >
                      {form.multiplierInvalid ? t("cred_multiplier_invalid") : t("cred_multiplier_help")}
                    </p>
                  </Field>
                )}

                {(selected?.notes || presetPolicyNotice) && (
                  <div className="flex flex-col gap-1 rounded-lg border border-border bg-muted/50 px-3 py-2 text-sm text-subtle-foreground">
                    {selected?.notes && <p>{selected.notes}</p>}
                    {presetPolicyNotice && (
                      <ProviderPolicyNotice
                        notice={presetPolicyNotice}
                        className={selected?.notes ? "text-xs text-muted-foreground" : undefined}
                      />
                    )}
                  </div>
                )}
              </>
            )}

            {submitError && (
              <p role="alert" className="text-sm text-destructive">
                {submitError}
              </p>
            )}

            {testResult && <TestResultPanel result={testResult} />}
          </div>
        </DialogBody>
        <DialogFooter>
          {!isSubscription && (
            <Button
              variant="outline"
              onClick={() => void handleTest()}
              disabled={
                testing ||
                submitting ||
                importSource !== null ||
                !form.apiKey.trim() ||
                !form.baseUrl.trim() ||
                baseUrlRejected
              }
              data-testid="test-connection"
              className="mr-auto"
            >
              {testing ? <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" /> : null}
              {testing ? t("cred_testing") : t("cred_test_label")}
            </Button>
          )}
          <Button variant="outline" onClick={onClose} disabled={submitting}>
            {t("common:cancel")}
          </Button>
          <Button onClick={() => void handleSubmit()} disabled={submitDisabled}>
            {submitting ? <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" /> : null}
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
  trailing,
}: {
  label: string;
  htmlFor: string;
  children: ReactNode;
  trailing?: ReactNode;
}) {
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex min-h-6 items-center justify-between gap-3">
        <label htmlFor={htmlFor} className="text-sm font-medium">
          {label}
        </label>
        {trailing}
      </div>
      {children}
    </div>
  );
}

function RoutingField({
  id,
  label,
  desc,
  envVar,
  value,
  onChange,
  options,
}: {
  id: string;
  label: string;
  desc: string;
  envVar: string;
  value: string;
  onChange: (v: string) => void;
  options: string[];
}) {
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={id} className="text-sm font-medium">
        {label}
      </label>
      <p id={`${id}-desc`} className="text-xs text-muted-foreground">
        {desc}
      </p>
      <ModelIdField
        id={id}
        value={value}
        onChange={onChange}
        options={options}
        placeholder={envVar}
        aria-describedby={`${id}-desc`}
      />
    </div>
  );
}
