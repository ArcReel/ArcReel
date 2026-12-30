import { externalLinkClick } from "@/actions/external-link";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { CloudDownload, Eye, EyeOff, Loader2, MoreHorizontal, Plus, Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { DetailPane } from "@/components/studio/shared/DetailPane";
import { SaveBar } from "@/components/shared/edit-unit/SaveBar";
import { PartialSaveError, useEditUnit } from "@/components/shared/edit-unit/useEditUnit";
import { ProviderIcon } from "@/components/shared/model-config/ProviderIcon";
import { TruncatedText } from "@/components/shared/TruncatedText";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogBody,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button, buttonVariants } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useAppStore } from "@/stores/app-store";
import { useEndpointCatalogStore } from "@/stores/endpoint-catalog-store";
import type {
  ConnectivityCheckResult,
  CustomProviderInfo,
  EndpointKey,
  ProviderMultiplierInfo,
  SponsorPreset,
} from "@/types";
import { errMsg, reportNonAbortError, voidCall } from "@/utils/async";
import { DurationParseError } from "@/utils/duration_format";
import { formatNameList } from "@/utils/list-format";
import { parseMultiplier } from "@/utils/providers/multiplier";
import { matchSponsorPreset } from "@/utils/providers/sponsors";
import { ConnectivityDiagnosticCard } from "./ConnectivityDiagnosticCard";
import { FieldHint, FieldRow } from "./CustomProviderFieldRow";
import { ModelTable } from "./CustomProviderModelTable";
import { DURATION_ERROR_KEY } from "./durationErrors";
import { FetchModelsDialog } from "./FetchModelsDialog";
import { BillingModeToggle } from "./BillingModeToggle";
import { ComfyuiWorkflowImport } from "./ComfyuiWorkflowImport";
import { ProviderModelList } from "./ProviderModelList";
import {
  isComfyuiEndpoint,
  isComfyuiProtocol,
  isComfyuiVideoEndpoint,
  mergeDiscoveredModels,
  toggleDefaultReducer,
  urlPreviewFor,
  type DiscoveryFormat,
} from "./customProviderHelpers";
import {
  DEFAULT_PROVIDER_MULTIPLIER,
  effectiveModelRows,
  formFromProvider,
  newModelRow,
  newProviderDefaultMultiplier,
  newProviderForm,
  parseOptionalMultiplier,
  parsePositiveInt,
  rowToInput,
  type CustomProviderFormValue,
  type ModelRow,
} from "./customProviderFormState";

function customProviderKey(id: number): string {
  return `custom-${id}`;
}

const DISCOVERY_FORMAT_OPTIONS: { value: DiscoveryFormat; labelKey: string }[] = [
  { value: "openai", labelKey: "discovery_format_openai" },
  { value: "anthropic", labelKey: "discovery_format_anthropic" },
  { value: "google", labelKey: "discovery_format_google" },
  { value: "comfyui", labelKey: "discovery_format_comfyui" },
];

function SponsorBanner({ sponsor }: { sponsor: SponsorPreset }) {
  const { t } = useTranslation("dashboard");
  return (
    <section
      aria-label={t("provider_sponsors")}
      className="surface-raised flex flex-wrap items-center gap-3 p-4 ring-1 ring-primary/30"
    >
      <ProviderIcon providerId={sponsor.icon_key} className="size-7 shrink-0" />
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <p className="text-sm font-medium wrap-anywhere">{sponsor.tagline}</p>
        {sponsor.benefit && <p className="text-sm text-subtle-foreground wrap-anywhere">{sponsor.benefit}</p>}
      </div>
      <a
        href={sponsor.url} onClick={externalLinkClick("provider_key")}
        target="_blank"
        rel="noopener noreferrer"
        className={buttonVariants({ variant: "outline", size: "sm" })}
      >
        {t("provider_get_key")} ↗
      </a>
    </section>
  );
}

interface CustomProviderFormProps {
  existing?: CustomProviderInfo | null;
  providerMultiplier?: ProviderMultiplierInfo;
  initialBaseUrl?: string;
  initialEndpoint?: EndpointKey;
  /** 新建时预填的赞助商预设。 */
  sponsor?: SponsorPreset;
  /** 在架的赞助商预设；接口地址的主机名对应其一时显示赞助商介绍与获取 API Key 的链接。 */
  sponsors?: SponsorPreset[];
  comfyui?: boolean;
  focusModelId?: string;
  autoVerify?: boolean;
  onAutoVerifyConsumed?: () => void;
  onSaved: (provider?: CustomProviderInfo) => void;
  onDeleted?: () => void;
}

export function CustomProviderForm({
  existing,
  providerMultiplier,
  initialBaseUrl,
  initialEndpoint,
  sponsor,
  sponsors,
  comfyui = false,
  focusModelId,
  autoVerify = false,
  onAutoVerifyConsumed,
  onSaved,
  onDeleted,
}: CustomProviderFormProps) {
  const { t, i18n } = useTranslation(["dashboard", "common"]);

  const endpointToMediaType = useEndpointCatalogStore((s) => s.endpointToMediaType);
  const endpointToImageCapabilities = useEndpointCatalogStore((s) => s.endpointToImageCapabilities);
  const catalogEndpoints = useEndpointCatalogStore((s) => s.endpoints);
  const catalogInitialized = useEndpointCatalogStore((s) => s.initialized);
  const fetchEndpointCatalog = useEndpointCatalogStore((s) => s.fetch);
  useEffect(() => {
    void fetchEndpointCatalog();
  }, [fetchEndpointCatalog]);

  const [newForm] = useState(() => {
    const form = newProviderForm(initialBaseUrl ?? sponsor?.base_url, initialEndpoint);
    return sponsor ? { ...form, displayName: sponsor.display_name, pickedFormat: sponsor.discovery_format } : form;
  });
  const [savedMultiplier, setSavedMultiplier] = useState(providerMultiplier ?? DEFAULT_PROVIDER_MULTIPLIER);
  const source = useMemo(
    () => (existing ? formFromProvider(existing, savedMultiplier) : newForm),
    [existing, savedMultiplier, newForm],
  );

  const wiredFormat: DiscoveryFormat | null = useMemo(() => {
    if (comfyui) return "comfyui";
    const descriptor = catalogEndpoints.find((item) => item.key === initialEndpoint);
    return descriptor && isComfyuiEndpoint(descriptor) ? "comfyui" : null;
  }, [catalogEndpoints, initialEndpoint, comfyui]);
  const formatOf = useCallback(
    (value: CustomProviderFormValue): DiscoveryFormat => value.pickedFormat ?? wiredFormat ?? "openai",
    [wiredFormat],
  );
  const deriveModels = useCallback(
    (value: CustomProviderFormValue) =>
      effectiveModelRows(
        value.models,
        catalogInitialized ? catalogEndpoints : null,
        isComfyuiProtocol(formatOf(value)),
      ),
    [catalogInitialized, catalogEndpoints, formatOf],
  );

  const [connectionVersion, setConnectionVersion] = useState(0);
  const deletedRef = useRef(false);
  const openCreated = useRef(false);
  const allowNavigation = useCallback(() => {
    // 保存期间的跳转由 LeaveGuard 暂存，创建成功时不能用详情地址覆盖它。
    openCreated.current = false;
    return deletedRef.current;
  }, []);

  const save = useCallback(
    async (
      value: CustomProviderFormValue,
      savedValue: CustomProviderFormValue,
    ): Promise<CustomProviderFormValue | void> => {
      const discoveryFormat = formatOf(value);
      const keyOptional = value.noApiKey || isComfyuiProtocol(discoveryFormat);
      const models = deriveModels(value);
      const enabledModels = models.filter((m) => m.is_enabled);
      const fail = (message: string): never => {
        throw new Error(message);
      };
      if (!value.displayName.trim()) fail(t("fill_provider_name"));
      if (!value.baseUrl.trim()) fail(t("fill_base_url"));
      if (!existing && !keyOptional && !value.apiKey.trim()) fail(t("fill_api_key"));
      if (!existing && enabledModels.length === 0) fail(t("enable_one_model"));
      if (enabledModels.some((m) => !m.model_id.trim())) fail(t("enabled_model_needs_id"));
      const catalogPending =
        !catalogInitialized &&
        value.models.length > 0 &&
        (initialEndpoint !== undefined || value.pickedFormat !== null);
      if (catalogPending) fail(t("cp_endpoint_catalog_pending"));
      if (models.some((m) => !m.endpoint)) fail(t("cp_model_endpoint_unselected"));
      if (models.some((m) => parseMultiplier(m.multiplier_text) === undefined)) fail(t("cp_model_multiplier_invalid"));
      const durationsEditable = (endpoint: EndpointKey) => {
        const descriptor = catalogEndpoints.find((item) => item.key === endpoint);
        return descriptor !== undefined && isComfyuiVideoEndpoint(descriptor) && !descriptor.duration_tier_empty;
      };
      let payloadModels;
      try {
        payloadModels = models.map((m) => rowToInput(m, { durationsEditable: durationsEditable(m.endpoint) }));
      } catch (e) {
        if (e instanceof DurationParseError) {
          fail(t("supported_durations_invalid", { message: t(DURATION_ERROR_KEY[e.code], e.params) }));
        }
        throw e;
      }
      const imageMax = parsePositiveInt(value.imageMaxWorkers);
      const videoMax = parsePositiveInt(value.videoMaxWorkers);
      const audioMax = parsePositiveInt(value.audioMaxWorkers);
      if (imageMax === undefined || videoMax === undefined || audioMax === undefined) fail(t("max_workers_invalid"));
      const multiplier = parseOptionalMultiplier(value.providerMultiplier);
      if (multiplier === undefined) fail(t("cp_provider_multiplier_invalid"));

      const workers = { image_max_workers: imageMax ?? null, video_max_workers: videoMax ?? null, audio_max_workers: audioMax ?? null };
      if (existing) {
        const updated = await API.fullUpdateCustomProvider(existing.id, {
          display_name: value.displayName,
          base_url: value.baseUrl,
          billing_mode: value.billingMode,
          ...(value.noApiKey ? { api_key: "" } : value.apiKey ? { api_key: value.apiKey } : {}),
          ...workers,
        });
        useAppStore.getState().invalidateCapabilities();
        if (value.apiKey || value.noApiKey || value.baseUrl !== savedValue.baseUrl || value.billingMode !== savedValue.billingMode) {
          setConnectionVersion((version) => version + 1);
        }
        let multiplierInfo = savedMultiplier;
        let multiplierError: unknown = null;
        if (value.providerMultiplier !== savedValue.providerMultiplier) {
          try {
            multiplierInfo = await API.setProviderMultiplier(customProviderKey(existing.id), multiplier ?? null);
          } catch (e) {
            multiplierError = e;
          }
        }
        setSavedMultiplier(multiplierInfo);
        onSaved(updated);
        const savedForm = formFromProvider(updated, multiplierInfo);
        if (multiplierError) {
          throw new PartialSaveError(t("cp_provider_multiplier_save_failed", { message: errMsg(multiplierError) }), {
            saved: savedForm,
            value: { ...savedForm, providerMultiplier: value.providerMultiplier },
            cause: multiplierError,
          });
        }
        return savedForm;
      }
      const created = await API.createCustomProvider({
        setup_method: sponsor ? "preset" : initialEndpoint || models.some((row) => row.importedWorkflow) ? "import" : "manual",
        display_name: value.displayName,
        discovery_format: discoveryFormat,
        base_url: value.baseUrl,
        api_key: value.noApiKey ? "" : value.apiKey,
        billing_mode: value.billingMode,
        models: payloadModels,
        ...workers,
      });
      useAppStore.getState().invalidateCapabilities();
      if (multiplier != null && multiplier !== newProviderDefaultMultiplier(isComfyuiProtocol(discoveryFormat))) {
        try {
          await API.setProviderMultiplier(customProviderKey(created.id), multiplier);
        } catch (e) {
          const message = t("cp_provider_multiplier_create_failed", { message: errMsg(e) });
          useAppStore.getState().pushToast(message, "error");
        }
      }
      onSaved(openCreated.current ? created : undefined);
    },
    [formatOf, deriveModels, t, existing, catalogInitialized, catalogEndpoints, initialEndpoint, sponsor, savedMultiplier, onSaved],
  );

  const unit = useEditUnit({ source, save, allowNavigation });
  // 只有表单内的保存需要接着打开新方案。「保存并离开」沿用原目的地。
  const saveHere = () => {
    openCreated.current = true;
    return unit.save();
  };
  const value = unit.value;
  const setValue = unit.setValue;
  const discoveryFormat = formatOf(value);
  const isComfyui = isComfyuiProtocol(discoveryFormat);
  const models = useMemo(() => deriveModels(value), [deriveModels, value]);
  const matchedSponsor = isComfyui ? undefined : matchSponsorPreset(value.baseUrl, sponsors ?? (sponsor ? [sponsor] : []));

  const setField = useCallback(
    <K extends keyof CustomProviderFormValue>(key: K, next: CustomProviderFormValue[K]) =>
      setValue((prev) => ({ ...prev, [key]: next })),
    [setValue],
  );

  const updateModels = useCallback(
    (change: (rows: ModelRow[]) => ModelRow[]) =>
      setValue((prev) => ({ ...prev, models: change(deriveModels(prev)) })),
    [setValue, deriveModels],
  );

  const [expanded, setExpanded] = useState<ReadonlySet<string>>(() => new Set(source.models.map((m) => m.key)));
  const toggleExpanded = useCallback((key: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }, []);

  const comfyuiEndpoints = useMemo(() => catalogEndpoints.filter(isComfyuiEndpoint), [catalogEndpoints]);
  const noComfyuiEndpointYet = isComfyui && comfyuiEndpoints.length === 0;
  const addModel = (workflow?: { key: string; display_name: string }) => {
    let endpoint: EndpointKey | undefined;
    if (isComfyui) endpoint = comfyuiEndpoints[0]?.key;
    else if (discoveryFormat === "anthropic") endpoint = "anthropic-messages";
    const row = newModelRow(workflow
      ? { endpoint: workflow.key, model_id: workflow.display_name, importedWorkflow: true }
      : endpoint ? { endpoint } : undefined);
    updateModels((rows) => [...rows, row]);
    setExpanded((prev) => new Set(prev).add(row.key));
  };

  const [testing, setTesting] = useState(false);
  const [autoVerifying, setAutoVerifying] = useState(false);
  const [testResult, setTestResult] = useState<ConnectivityCheckResult | null>(null);
  const testGenRef = useRef(0);
  const testAbortRef = useRef<AbortController | null>(null);
  const autoVerifiedIdRef = useRef<number | null>(null);
  const showError = useCallback((msg: string) => useAppStore.getState().pushToast(msg, "error"), []);

  const invalidateTest = useCallback(() => {
    testGenRef.current += 1;
    testAbortRef.current?.abort();
    testAbortRef.current = null;
    setTesting(false);
    setAutoVerifying(false);
    setTestResult(null);
  }, []);

  const runConnectivityCheck = useCallback(
    async (
      request: (signal: AbortSignal) => Promise<ConnectivityCheckResult>,
      options: { auto?: boolean } = {},
    ) => {
      const auto = Boolean(options.auto);
      const gen = testGenRef.current + 1;
      testGenRef.current = gen;
      testAbortRef.current?.abort();
      const controller = new AbortController();
      testAbortRef.current = controller;

      setTesting(true);
      setAutoVerifying(auto);
      setTestResult(null);
      try {
        const res = await request(controller.signal);
        if (controller.signal.aborted || testGenRef.current !== gen) return;
        setTestResult(res);
      } catch (e) {
        if (controller.signal.aborted || testGenRef.current !== gen) return;
        setTestResult({
          success: false,
          operation: null,
          latency_ms: null,
          error_code: "unknown",
          message: errMsg(e, t("connectivity_check_failed")),
        });
      } finally {
        if (testAbortRef.current === controller) {
          testAbortRef.current = null;
        }
        if (!controller.signal.aborted && testGenRef.current === gen) {
          setTesting(false);
        }
      }
    },
    [t],
  );

  useEffect(() => {
    return () => {
      testGenRef.current += 1;
      testAbortRef.current?.abort();
      testAbortRef.current = null;
    };
  }, [existing?.id]);

  useEffect(() => {
    if (!autoVerify || !existing) return;
    if (autoVerifiedIdRef.current === existing.id) return;
    autoVerifiedIdRef.current = existing.id;
    onAutoVerifyConsumed?.();
    void runConnectivityCheck((signal) => API.checkCustomConnectivityById(existing.id, { signal }), { auto: true });
  }, [autoVerify, existing, onAutoVerifyConsumed, runConnectivityCheck]);

  const setConnectionField = useCallback(
    <K extends keyof CustomProviderFormValue>(key: K, next: CustomProviderFormValue[K]) => {
      invalidateTest();
      setField(key, next);
    },
    [invalidateTest, setField],
  );

  const baseUrlChanged = !!existing && value.baseUrl.trim() !== existing.base_url.trim();
  const useStoredCredential = !!existing && !value.apiKey && !baseUrlChanged && !value.noApiKey;
  const keyOptional = value.noApiKey || isComfyui;

  const checkConnectionInputs = () => {
    if (!value.baseUrl) {
      showError(t("fill_base_url_first"));
      return false;
    }
    if (!useStoredCredential && !keyOptional && !value.apiKey) {
      showError(t(baseUrlChanged ? "base_url_changed_reenter_key" : "fill_api_key_first"));
      return false;
    }
    return true;
  };

  const [fetchConnection, setFetchConnection] = useState<{
    discovery_format: DiscoveryFormat;
    base_url: string;
    api_key: string;
  } | null>(null);
  const openFetch = () => {
    if (!checkConnectionInputs()) return;
    setFetchConnection({ discovery_format: discoveryFormat, base_url: value.baseUrl, api_key: value.apiKey });
  };
  const syncDraft = async () => {
    if (!fetchConnection) throw new Error(t("discovery_not_applicable"));
    const res = await API.discoverModels(fetchConnection);
    if (res.not_applicable) throw new Error(res.reason ?? t("discovery_not_applicable"));
    const { endpointToMediaType, endpointToImageCapabilities } = useEndpointCatalogStore.getState();
    const discovered = res.models.map((m) => ({ ...m, model_id: m.model_id.trim() }));
    const discoveredById = new Map(discovered.map((m) => [m.model_id, m]));
    let updated = 0;
    const nextExisting = models.map((row) => {
      const match = discoveredById.get(row.model_id.trim());
      const nextName = match?.display_name?.trim();
      if (nextName && !row.display_name.trim()) {
        updated += 1;
        return { ...row, display_name: nextName };
      }
      return row;
    });
    const known = new Set(models.map((m) => m.model_id.trim()));
    const rows = discovered.filter((m) => !known.has(m.model_id)).map((model) => newModelRow({
      model_id: model.model_id,
      display_name: model.display_name,
      endpoint: model.endpoint,
      is_default: model.is_default,
      matched_entry: model.matched_entry,
      path_overrides: model.path_overrides ?? null,
      path_overrides_by_endpoint: model.path_overrides_by_endpoint ?? null,
    }));
    if (rows.length || updated > 0) {
      updateModels(() => (rows.length
        ? mergeDiscoveredModels(nextExisting, rows, endpointToMediaType, endpointToImageCapabilities)
        : nextExisting));
    }
    return { added: rows.length, updated, removed: 0, skipped: [], warnings: [] };
  };

  const handleTest = async () => {
    if (!checkConnectionInputs()) {
      invalidateTest();
      return;
    }
    await runConnectivityCheck((signal) =>
      useStoredCredential && existing
        ? API.checkCustomConnectivityById(existing.id, { signal })
        : API.checkCustomConnectivity(
            {
              discovery_format: discoveryFormat,
              base_url: value.baseUrl,
              api_key: value.apiKey,
            },
            { signal },
          ),
    );
  };

  const [authFreeEndpoints, setAuthFreeEndpoints] = useState<Set<string> | null>(null);
  useEffect(() => {
    if (!value.noApiKey) return;
    const controller = new AbortController();
    voidCall(
      API.listCustomEndpoints({ signal: controller.signal })
        .then((res) => {
          if (controller.signal.aborted) return;
          setAuthFreeEndpoints(
            new Set(
              res.endpoints
                .filter((e) => {
                  const auth = e.definition?.auth;
                  return Object.keys(auth?.headers ?? {}).length === 0 && Object.keys(auth?.query ?? {}).length === 0;
                })
                .map((e) => e.key),
            ),
          );
        })
        .catch((err: unknown) => {
          // 拉不到时不提示：联动提示是辅助信息，缺失好过误报。
          reportNonAbortError("custom-provider:auth-free-endpoints", err, controller.signal);
        }),
    );
    return () => controller.abort();
  }, [value.noApiKey]);
  const keyRequiringModels =
    authFreeEndpoints === null
      ? []
      : (existing?.models ?? models)
          .filter((m) => m.is_enabled && m.model_id.trim() && !authFreeEndpoints.has(m.endpoint))
          .map((m) => m.model_id);

  const refreshAfterModelChange = useCallback(() => {
    if (!existing) return;
    voidCall(
      API.getCustomProvider(existing.id)
        .then((updated) => onSaved(updated))
        .catch((err: unknown) => {
          reportNonAbortError("custom-provider:refresh-after-model-change", err);
          onSaved();
        }),
    );
  }, [existing, onSaved]);

  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const handleDelete = async () => {
    if (!existing) return;
    invalidateTest();
    setDeleting(true);
    setDeleteError(null);
    try {
      await API.deleteCustomProvider(existing.id);
      useAppStore.getState().invalidateCapabilities();
      deletedRef.current = true;
      setConfirmDelete(false);
      onDeleted?.();
    } catch (e) {
      setDeleteError(errMsg(e));
    } finally {
      setDeleting(false);
    }
  };

  const [showApiKey, setShowApiKey] = useState(false);
  const nameId = useId();
  const urlId = useId();
  const keyId = useId();
  const formatId = useId();
  const modelsHeadingId = useId();
  const connectionHeadingId = useId();
  const concurrencyHeadingId = useId();
  const billingHeadingId = useId();
  const providerMultiplierInvalid = parseOptionalMultiplier(value.providerMultiplier) === undefined;
  const urlPreview = urlPreviewFor(discoveryFormat, value.baseUrl);
  const hasUnsetEndpoint = models.some((m) => !m.endpoint);
  const workersPlaceholder = isComfyui ? t("cp_max_workers_placeholder_comfyui") : t("cp_max_workers_placeholder");
  const protocolName = t(DISCOVERY_FORMAT_OPTIONS.find((o) => o.value === discoveryFormat)?.labelKey ?? "");

  const header = (
    <div className="mx-auto flex w-full max-w-4xl flex-wrap items-start gap-3">
      {comfyui || existing?.discovery_format === "comfyui" ? (
        <ProviderIcon providerId="comfyui" className="size-8 shrink-0" />
      ) : matchedSponsor ? (
        <ProviderIcon providerId={matchedSponsor.icon_key} className="size-8 shrink-0" />
      ) : (
        <span
          aria-hidden
          className="mt-0.5 inline-flex size-7 shrink-0 items-center justify-center rounded-md border border-border bg-muted text-sm text-subtle-foreground"
        >
          {existing ? (Array.from(existing.display_name)[0] ?? "?") : <Plus className="size-4" />}
        </span>
      )}
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <h2 className="min-w-0 text-lg font-medium">
          {existing ? <TruncatedText text={existing.display_name} /> : comfyui ? "ComfyUI" : t("add_custom_provider_title")}
        </h2>
        {existing && (
          <p className="flex min-w-0 flex-wrap items-center gap-2 text-sm text-muted-foreground">
            <span className="shrink-0">{protocolName}</span>
            <span aria-hidden>·</span>
            <TruncatedText text={existing.base_url} className="font-mono" />
          </p>
        )}
      </div>
      <Button variant="outline" size="sm" onClick={() => void handleTest()}>
        {testing && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
        {testing ? t("connectivity_checking") : t("connectivity_check")}
      </Button>
      {existing && (
        <DropdownMenu>
          <DropdownMenuTrigger
            render={<Button variant="ghost" size="icon-sm" aria-label={t("cp_more_actions")} />}
          >
            <MoreHorizontal />
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem
              variant="destructive"
              onClick={() => {
                setDeleteError(null);
                setConfirmDelete(true);
              }}
            >
              <Trash2 />
              {t("cp_delete_provider")}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      )}
    </div>
  );

  return (
    <DetailPane header={header} footer={<SaveBar unit={{ ...unit, save: saveHere }} />}>
      <div className="mx-auto flex w-full max-w-4xl flex-col gap-6 px-4 pt-3 pb-6 sm:px-6 xl:px-8">
        {matchedSponsor && <SponsorBanner sponsor={matchedSponsor} />}
        <section data-onboarding="custom-provider-connect" aria-labelledby={connectionHeadingId} className="surface-raised flex flex-col gap-4 p-4 ring-1 ring-border/60">
          <h3 id={connectionHeadingId} className="text-base font-medium">
            {t("cp_connection_heading")}
          </h3>
          <FieldRow label={t("cp_name_label")} htmlFor={nameId}>
            <Input
              id={nameId}
              autoComplete="off"
              value={value.displayName}
              onChange={(e) => setField("displayName", e.target.value)}
              placeholder={t("cp_name_placeholder")}
            />
          </FieldRow>
          {!comfyui && (
            <FieldRow
              label={t("discovery_format_label")}
              htmlFor={formatId}
              hint={<FieldHint>{existing ? t("cp_protocol_locked_hint") : t("discovery_format_help")}</FieldHint>}
            >
              <Select<DiscoveryFormat>
                value={discoveryFormat}
                onValueChange={(next) => next && setConnectionField("pickedFormat", next)}
                disabled={!!existing}
                items={DISCOVERY_FORMAT_OPTIONS.map((o) => ({ value: o.value, label: t(o.labelKey) }))}
              >
                <SelectTrigger id={formatId} className="w-56">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {DISCOVERY_FORMAT_OPTIONS.map((o) => (
                    <SelectItem key={o.value} value={o.value}>
                      {t(o.labelKey)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </FieldRow>
          )}
          <FieldRow
            label={t("cp_base_url_label")}
            htmlFor={urlId}
            hint={
              urlPreview ? (
                <FieldHint>
                  {t("preview_url")}
                  <span className="font-mono break-all">{urlPreview}</span>
                </FieldHint>
              ) : discoveryFormat === "openai" ? (
                <FieldHint>{t("cp_base_url_root_hint")}</FieldHint>
              ) : undefined
            }
          >
            <Input
              id={urlId}
              type="url"
              autoComplete="off"
              value={value.baseUrl}
              onChange={(e) => setConnectionField("baseUrl", e.target.value)}
              placeholder="https://api.example.com"
            />
          </FieldRow>
          <FieldRow
            label={t("credential_secret_label")}
            htmlFor={value.noApiKey ? undefined : keyId}
            hint={
              value.noApiKey && keyRequiringModels.length > 0 ? (
                <FieldHint tone="warn">
                  {t("cp_no_api_key_conflict", { models: formatNameList(keyRequiringModels, i18n.language) })}
                </FieldHint>
              ) : undefined
            }
          >
            {!value.noApiKey && (
              <div className="flex min-w-0 items-center gap-1">
                <Input
                  mono
                  id={keyId}
                  type={showApiKey ? "text" : "password"}
                  autoComplete="off"
                  value={value.apiKey}
                  onChange={(e) => setConnectionField("apiKey", e.target.value)}
                  placeholder={
                    existing ? existing.api_key_masked || t("keep_existing_key_hint") : t("enter_api_key_placeholder")
                  }
                />
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label={showApiKey ? t("common:hide") : t("common:show")}
                  onClick={() => setShowApiKey((v) => !v)}
                >
                  {showApiKey ? <EyeOff aria-hidden /> : <Eye aria-hidden />}
                </Button>
              </div>
            )}
            <label className="flex items-center gap-2 text-sm text-subtle-foreground">
              <Checkbox
                checked={value.noApiKey}
                onCheckedChange={(checked) => {
                  invalidateTest();
                  setValue((prev) => ({ ...prev, noApiKey: checked, apiKey: checked ? "" : prev.apiKey }));
                }}
              />
              {t("cp_no_api_key")}
            </label>
          </FieldRow>
          {isComfyui && <p className="text-sm text-muted-foreground">{t("cp_comfyui_connectivity_hint")}</p>}
          {(testing || testResult) && (
            <ConnectivityDiagnosticCard
              checking={testing}
              autoVerifying={autoVerifying}
              result={testResult}
              onRetry={testResult && !testResult.success ? () => void handleTest() : undefined}
            />
          )}
        </section>

        <section aria-labelledby={billingHeadingId} className="surface-raised flex flex-col gap-4 p-4 ring-1 ring-border/60">
          <h3 id={billingHeadingId} className="text-base font-medium">{t("cp_billing_heading")}</h3>
          <FieldRow
            label={t("billing_mode_label")}
            hint={<FieldHint>{t("billing_mode_help")}</FieldHint>}
          >
            <BillingModeToggle
              value={value.billingMode}
              onChange={(next) => setField("billingMode", next)}
            />
          </FieldRow>
          <FieldRow
            label={t("cp_provider_multiplier_label")}
            htmlFor={`${billingHeadingId}-input`}
            hint={
              providerMultiplierInvalid ? (
                <FieldHint tone="warn">{t("cp_multiplier_invalid")}</FieldHint>
              ) : value.billingMode === "metered" ? <FieldHint>{t("cp_provider_multiplier_help")}</FieldHint> : undefined
            }
          >
            <Input
              id={`${billingHeadingId}-input`}
              inputMode="decimal"
              autoComplete="off"
              className="w-32"
              value={value.providerMultiplier}
              onChange={(e) => setField("providerMultiplier", e.target.value)}
              placeholder={t("cp_provider_multiplier_placeholder", {
                value: existing ? savedMultiplier.default : newProviderDefaultMultiplier(isComfyui),
              })}
              disabled={value.billingMode === "subscription" && !providerMultiplierInvalid}
              aria-invalid={providerMultiplierInvalid}
            />
          </FieldRow>
        </section>

        {existing ? (
          <ProviderModelList
            connectionVersion={connectionVersion}
            providerId={customProviderKey(existing.id)}
            providerName={existing.display_name}
            custom={{ id: existing.id, baseUrl: existing.base_url, protocol: existing.discovery_format }}
            initialModelId={focusModelId}
            onModelsChanged={refreshAfterModelChange}
            subscription={existing.billing_mode === "subscription"}
            providerMultiplier={savedMultiplier.multiplier}
          />
        ) : (
          <section data-onboarding="custom-provider-models" aria-labelledby={modelsHeadingId} className="flex min-w-0 flex-col gap-3">
            <div className="flex flex-wrap items-center gap-2">
              <h3 id={modelsHeadingId} className="mr-auto text-base font-medium">
                {t("model_list")}
                {models.length > 0 && <span className="ml-2 text-muted-foreground tabular-nums">{models.length}</span>}
              </h3>
              {isComfyui ? <ComfyuiWorkflowImport onImported={addModel} /> : (
                <Button variant="outline" size="sm" onClick={openFetch}>
                  <CloudDownload aria-hidden data-icon="inline-start" />
                  {t("pm_fetch_models")}
                </Button>
              )}
              <Button variant="outline" size="sm" disabled={noComfyuiEndpointYet} onClick={() => addModel()}>
                <Plus aria-hidden data-icon="inline-start" />
                {t("add_model_manually")}
              </Button>
            </div>
            {isComfyui && <p className="text-sm text-muted-foreground">{t("discovery_not_applicable")}</p>}
            {hasUnsetEndpoint && <p className="text-sm text-warn">{t("cp_model_endpoint_unselected")}</p>}
            {models.length > 0 ? (
              <ModelTable
                rows={models}
                protocol={discoveryFormat}
                baseUrl={value.baseUrl}
                expanded={expanded}
                onToggleExpanded={toggleExpanded}
                onUpdate={(key, patch) =>
                  updateModels((rows) => rows.map((m) => (m.key === key ? { ...m, ...patch } : m)))
                }
                onRemove={(key) => updateModels((rows) => rows.filter((m) => m.key !== key))}
                onToggleDefault={(key) =>
                  updateModels((rows) => toggleDefaultReducer(rows, key, endpointToMediaType, endpointToImageCapabilities))
                }
                onSetEnabled={(keys, enabled) => {
                  const selected = new Set(keys);
                  updateModels((rows) => rows.map((m) => (selected.has(m.key) ? { ...m, is_enabled: enabled } : m)));
                }}
              />
            ) : (
              <p className="rounded-lg border border-dashed border-input px-4 py-6 text-center text-sm text-muted-foreground">
                {noComfyuiEndpointYet
                  ? t("cp_comfyui_no_endpoint_hint")
                  : isComfyui
                    ? t("cp_comfyui_add_model_hint")
                    : t("cp_models_empty_hint")}
              </p>
            )}
            <FetchModelsDialog
              open={fetchConnection !== null}
              onOpenChange={(open) => {
                if (!open) setFetchConnection(null);
              }}
              providerName={value.displayName.trim() || t("add_custom_provider_title")}
              sync={syncDraft}
            />
          </section>
        )}

        <section aria-labelledby={concurrencyHeadingId} className="flex flex-col gap-4">
          <div className="flex flex-col gap-1">
            <h3 id={concurrencyHeadingId} className="text-base font-medium">
              {t("cp_concurrency_label")}
            </h3>
            <p className="text-sm text-muted-foreground">
              {isComfyui ? t("cp_concurrency_help_comfyui") : t("cp_concurrency_help")}
            </p>
          </div>
          {(
            [
              ["imageMaxWorkers", "cp_image_max_workers_label"],
              ["videoMaxWorkers", "cp_video_max_workers_label"],
              ["audioMaxWorkers", "cp_audio_max_workers_label"],
            ] as const
          ).map(([field, labelKey]) => (
            <FieldRow key={field} label={t(labelKey)} htmlFor={`${concurrencyHeadingId}-${field}`}>
              <Input
                id={`${concurrencyHeadingId}-${field}`}
                type="number"
                min={1}
                step={1}
                inputMode="numeric"
                autoComplete="off"
                className="w-32"
                value={value[field]}
                onChange={(e) => setField(field, e.target.value)}
                placeholder={workersPlaceholder}
              />
            </FieldRow>
          ))}
        </section>
      </div>

      {existing && (
        <AlertDialog
          open={confirmDelete}
          onOpenChange={(open) => {
            if (!open && !deleting) setConfirmDelete(false);
          }}
        >
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>{t("cp_delete_provider_title", { name: existing.display_name })}</AlertDialogTitle>
            </AlertDialogHeader>
            <AlertDialogBody tabIndex={0} role="region" aria-label={t("cp_delete_provider_title", { name: existing.display_name })}>
              <div className="flex flex-col gap-2">
                <AlertDialogDescription>
                  {t("cp_delete_provider_description", { count: existing.models.length })}
                </AlertDialogDescription>
                {deleteError && (
                  <p role="alert" className="text-sm wrap-break-word text-destructive">
                    {t("delete_failed", { message: deleteError })}
                  </p>
                )}
              </div>
            </AlertDialogBody>
            <AlertDialogFooter>
              <AlertDialogCancel disabled={deleting}>{t("common:cancel")}</AlertDialogCancel>
              <AlertDialogAction variant="destructive" disabled={deleting} onClick={() => void handleDelete()}>
                {deleting && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
                {t("cp_delete_provider")}
              </AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      )}
    </DetailPane>
  );
}

