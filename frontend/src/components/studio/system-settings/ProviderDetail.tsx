import { cn } from "cn";
import { MEDIA_COLOR } from "./providerModelDisplay";
import { ProviderDetailSkeleton } from "../shared/StudioSkeleton";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { ChevronRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import { errMsg, reportNonAbortError, voidCall } from "@/utils/async";
import { ProviderIcon } from "@/components/shared/model-config/ProviderIcon";
import { ProviderPolicyNotice } from "@/components/shared/model-config/ProviderPolicyNotice";
import { PROVIDER_POLICY_NOTICES } from "@/components/shared/model-config/providerPolicyNotices";
import { CredentialList } from "@/components/studio/system-settings/CredentialList";
import { DetailPane } from "@/components/studio/shared/DetailPane";
import { SaveBar } from "@/components/shared/edit-unit/SaveBar";
import { PartialSaveError, useEditUnit } from "@/components/shared/edit-unit/useEditUnit";
import { FieldHint } from "@/components/studio/system-settings/CustomProviderFieldRow";
import { ProviderModelList } from "@/components/studio/system-settings/ProviderModelList";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Input } from "@/components/ui/input";
import type { ProviderConfigDetail, ProviderField, ProviderMultiplierInfo } from "@/types";
import { parseMultiplier } from "@/utils/providers/multiplier";

const MEDIA_TYPE_ORDER = ["image", "video", "text", "audio"];
const MEDIA_TYPE_LABEL_KEY: Record<string, string> = {
  image: "media_type_image",
  video: "media_type_video",
  text: "media_type_text",
  audio: "media_type_audio",
};

function mediaTypeRank(kind: string): number {
  const idx = MEDIA_TYPE_ORDER.indexOf(kind);
  return idx === -1 ? MEDIA_TYPE_ORDER.length : idx;
}

const STATUS_LABEL_KEY: Record<ProviderConfigDetail["status"], string> = {
  ready: "status_ready",
  unconfigured: "status_unconfigured",
  error: "status_error",
};

const FIELD_LABEL_KEY: Record<string, string> = {
  image_max_workers: "cp_image_max_workers_label",
  video_max_workers: "cp_video_max_workers_label",
  audio_max_workers: "cp_audio_max_workers_label",
  image_rpm: "provider_field_image_rpm",
  video_rpm: "provider_field_video_rpm",
  request_gap: "provider_field_request_gap",
  gcs_bucket: "provider_field_gcs_bucket",
  wan3_base_url: "provider_field_wan3_base_url",
};

const FIELD_HINT_KEY: Record<string, string> = {
  wan3_base_url: "provider_field_wan3_base_url_hint",
};

function fieldLabel(t: TFunction, field: ProviderField): string {
  const key = FIELD_LABEL_KEY[field.key];
  return key ? t(key) : field.label;
}

function fieldPlaceholder(t: TFunction, field: ProviderField): string | undefined {
  if (field.type === "number") return t("cp_max_workers_placeholder");
  if (field.type === "url") return t("default_url_placeholder");
  return field.placeholder;
}

type AdvancedValues = Record<string, string>;

function advancedValues(detail: ProviderConfigDetail | null): AdvancedValues {
  return Object.fromEntries((detail?.fields ?? []).map((field) => [field.key, field.value ?? ""]));
}

function multiplierText(info: ProviderMultiplierInfo | null): string {
  if (!info || info.multiplier === info.default) return "";
  return String(info.multiplier);
}

interface DetailValues {
  multiplier: string;
  advanced: AdvancedValues;
}

function isMultiplierValid(text: string): boolean {
  return !text.trim() || parseMultiplier(text) !== undefined;
}

function ProviderDetailHeader({ providerId, detail }: { providerId: string; detail: ProviderConfigDetail }) {
  const { t } = useTranslation("dashboard");
  const mediaTypes = [...(detail.media_types ?? [])].sort((a, b) => mediaTypeRank(a) - mediaTypeRank(b));
  const policyNotice = PROVIDER_POLICY_NOTICES[providerId];
  const description = detail.sponsor?.tagline || detail.description;
  return (
    <div className="flex items-start gap-3">
      <div className="surface-well grid size-12 shrink-0 place-items-center rounded-xl">
        <ProviderIcon providerId={providerId} className="size-9" />
      </div>
      <div className="flex min-w-0 flex-1 flex-col gap-1.5">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-xl font-semibold tracking-tight wrap-anywhere">{detail.display_name}</h2>
          <Badge variant={detail.status === "ready" ? "secondary" : "outline"}>
            {t(STATUS_LABEL_KEY[detail.status])}
          </Badge>
          <span className="ml-auto flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
            {mediaTypes.map((kind) => (
              <span key={kind} className="inline-flex items-center gap-1.5">
                <span aria-hidden className={cn("size-1.5 rounded-full", MEDIA_COLOR[kind as keyof typeof MEDIA_COLOR])} />
                {MEDIA_TYPE_LABEL_KEY[kind] ? t(MEDIA_TYPE_LABEL_KEY[kind]) : kind}
              </span>
            ))}
          </span>
        </div>
        {description && (
          <p className="truncate text-sm text-muted-foreground" title={description}>{description}</p>
        )}
        {detail.sponsor?.benefit && <p className="text-sm text-subtle-foreground">{detail.sponsor.benefit}</p>}
        {policyNotice && <ProviderPolicyNotice notice={policyNotice} className="text-xs text-muted-foreground" />}
      </div>
    </div>
  );
}

interface Props {
  providerId: string;
  initialModelId?: string;
  onSaved?: () => void;
}

export function ProviderDetail({ providerId, initialModelId, onSaved }: Props) {
  const { t, i18n } = useTranslation(["dashboard", "common"]);
  const [detail, setDetail] = useState<ProviderConfigDetail | null>(null);
  const [multiplier, setMultiplier] = useState<ProviderMultiplierInfo | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [multiplierError, setMultiplierError] = useState<string | null>(null);
  const loadError = detailError ?? multiplierError;
  const [reloadKey, setReloadKey] = useState(0);
  const detailRef = useRef<ProviderConfigDetail | null>(null);
  const detailAbortRef = useRef<AbortController | null>(null);
  const [advancedOpen, setAdvancedOpen] = useState<boolean>();
  const [subscription, setSubscription] = useState<boolean>();
  const [connectionVersion, setConnectionVersion] = useState(0);
  const multiplierInputId = useId();

  // Children need the config to render, but their first reads can start immediately.
  const credentials = useRef<ReturnType<typeof API.listCredentials> | null>(null);
  const models = useRef<ReturnType<typeof API.listProviderModels> | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    const options = { signal: controller.signal };
    credentials.current = API.listCredentials(providerId, options);
    models.current = API.listProviderModels(providerId, options);
    // A child may never mount if config loading fails. The original promises still reject for consumers.
    void Promise.allSettled([credentials.current, models.current]);
    return () => controller.abort();
  }, [providerId, reloadKey]);
  const takeCredentials = useCallback(() => {
    const pending = credentials.current;
    credentials.current = null;
    return pending;
  }, []);
  const takeModels = useCallback(() => {
    const pending = models.current;
    models.current = null;
    return pending;
  }, []);

  const applyDetail = useCallback((next: ProviderConfigDetail) => {
    detailRef.current = next;
    setDetail(next);
  }, []);

  const startDetailRequest = useCallback(() => {
    detailAbortRef.current?.abort();
    const controller = new AbortController();
    detailAbortRef.current = controller;
    return controller;
  }, []);

  useEffect(() => {
    const controller = startDetailRequest();
    voidCall(
      API.getProviderConfig(providerId, { signal: controller.signal })
        .then((res) => {
          if (controller.signal.aborted) return;
          applyDetail(res);
          setDetailError(null);
        })
        .catch((err: unknown) => {
          if (!controller.signal.aborted && detailRef.current === null) setDetailError(errMsg(err));
        }),
    );
    return () => controller.abort();
  }, [i18n.language, providerId, reloadKey, applyDetail, startDetailRequest]);

  useEffect(() => {
    const controller = new AbortController();
    voidCall(
      API.getProviderMultiplier(providerId, { signal: controller.signal })
        .then((res) => {
          if (!controller.signal.aborted) setMultiplier(res);
        })
        .catch((err: unknown) => {
          if (!controller.signal.aborted) setMultiplierError(errMsg(err));
        }),
    );
    return () => controller.abort();
  }, [providerId, reloadKey]);

  const refetchDetail = useCallback(async () => {
    const controller = startDetailRequest();
    const updated = await API.getProviderConfig(providerId, { signal: controller.signal });
    if (controller.signal.aborted) return null;
    applyDetail(updated);
    return updated;
  }, [providerId, applyDetail, startDetailRequest]);

  const handleCredentialChanged = useCallback(() => {
    setConnectionVersion((version) => version + 1);
    onSaved?.();
    voidCall(
      refetchDetail().catch((err: unknown) => {
        reportNonAbortError("provider-detail:refetch", err);
      }),
    );
  }, [onSaved, refetchDetail]);

  const source = useMemo<DetailValues>(
    () => ({ multiplier: multiplierText(multiplier), advanced: advancedValues(detail) }),
    [multiplier, detail],
  );
  const save = useCallback(
    async (value: DetailValues, saved: DetailValues): Promise<DetailValues | void> => {
      if (!isMultiplierValid(value.multiplier)) throw new Error(t("cp_multiplier_invalid"));
      const patch: Record<string, string | null> = {};
      for (const [key, next] of Object.entries(value.advanced)) {
        if (next !== saved.advanced[key]) patch[key] = next.trim() || null;
      }
      let advanced = value.advanced;
      if (Object.keys(patch).length > 0) {
        await API.patchProviderConfig(providerId, patch);
        useAppStore.getState().invalidateCapabilities();
        onSaved?.();
        try {
          const updated = await refetchDetail();
          if (updated) advanced = advancedValues(updated);
        } catch (err) {
          // 详情停在旧值即可
          reportNonAbortError("provider-detail:refetch-after-save", err);
        }
      }
      if (value.multiplier === saved.multiplier) return { multiplier: value.multiplier, advanced };
      try {
        const info = await API.setProviderMultiplier(providerId, parseMultiplier(value.multiplier) ?? null);
        setMultiplier(info);
        return { multiplier: multiplierText(info), advanced };
      } catch (err) {
        if (Object.keys(patch).length === 0) throw err;
        throw new PartialSaveError(t("pm_multiplier_save_failed", { message: errMsg(err) }), {
          saved: { multiplier: saved.multiplier, advanced },
          cause: err,
        });
      }
    },
    [providerId, onSaved, refetchDetail, t],
  );
  const unit = useEditUnit({ source, save });

  if (loadError) {
    return (
      <DetailPane>
        <div role="alert" className="flex flex-col items-start gap-3 p-6">
          <p className="text-sm font-medium text-warn">{t("common:load_failed")}</p>
          <p className="text-sm text-subtle-foreground">{loadError}</p>
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              setDetailError(null);
              setMultiplierError(null);
              setReloadKey((k) => k + 1);
            }}
          >
            {t("common:retry")}
          </Button>
        </div>
      </DetailPane>
    );
  }

  if (!detail || !multiplier) {
    return (
      <DetailPane>
        <ProviderDetailSkeleton />
      </DetailPane>
    );
  }

  const multiplierValid = isMultiplierValid(unit.value.multiplier);
  const overrides = [unit.value.multiplier, ...Object.values(unit.value.advanced)].filter((v) => v.trim()).length;
  const showSaveBar = unit.dirty || unit.status === "saving" || unit.status === "error";

  return (
    <DetailPane footer={showSaveBar && <SaveBar unit={unit} />}>
      <div className="mx-auto flex w-full max-w-4xl flex-col gap-6 px-4 pt-3 pb-6 sm:px-6 xl:px-8">
        <ProviderDetailHeader providerId={providerId} detail={detail} />
        <CredentialList
          takeInitial={takeCredentials}
          getKeyUrl={detail.sponsor?.url}
          providerId={providerId}
          supportsBaseUrl={detail.supports_base_url}
          defaultBaseUrl={detail.default_base_url}
          defaultBillingMode={detail.default_billing_mode}
          sitePresets={detail.site_presets}
          secretFields={detail.secret_fields}
          secretFieldGroups={detail.secret_field_groups}
          onChanged={handleCredentialChanged}
          onBillingChange={setSubscription}
        />

        <ProviderModelList
          takeInitial={takeModels}
          providerId={providerId}
          providerName={detail.display_name}
          connectionVersion={connectionVersion}
          initialModelId={initialModelId}
          onModelsChanged={onSaved}
          providerMultiplier={multiplier.multiplier}
          subscription={subscription ?? detail.default_billing_mode === "subscription"}
          mediaTypes={detail.media_types}
        />

        <Collapsible
          className="surface-raised ring-1 ring-border/60"
          open={advancedOpen ?? (unit.dirty || overrides > 0)}
          onOpenChange={setAdvancedOpen}
        >
          <h3>
            <CollapsibleTrigger className="flex w-full items-center gap-2 rounded-xl px-4 py-3.5 text-left focus-ring">
              <ChevronRight aria-hidden className="size-4 shrink-0 transition-transform in-data-panel-open:rotate-90" />
              <span className="text-base font-semibold">{t("advanced_config")}</span>
              <span className="ml-auto text-xs text-muted-foreground">
                {overrides ? t("advanced_overrides", { total: overrides })
                  : t("advanced_default_multiplier", { value: multiplier.default })}
              </span>
            </CollapsibleTrigger>
          </h3>
          <CollapsibleContent className="flex flex-col gap-3 border-t border-border/60 p-4">
            <label htmlFor={multiplierInputId} className="text-sm font-medium">
              {t("pm_multiplier_label")}
            </label>
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <Input
                id={multiplierInputId}
                inputMode="decimal"
                autoComplete="off"
                className="w-24"
                value={unit.value.multiplier}
                onChange={(e) => {
                  const next = e.target.value;
                  unit.setValue((prev) => ({ ...prev, multiplier: next }));
                }}
                placeholder={t("cp_provider_multiplier_placeholder", { value: multiplier.default })}
                disabled={subscription && multiplierValid}
                aria-invalid={!multiplierValid}
                aria-describedby={`${multiplierInputId}-help`}
              />
              <p id={`${multiplierInputId}-help`} className="text-sm text-muted-foreground">
                {subscription ? t("provider_included") : t("pm_multiplier_help")}
              </p>
            </div>
            {!multiplierValid && <FieldHint tone="warn">{t("cp_multiplier_invalid")}</FieldHint>}
            {detail.fields.length > 0 && (
              <p className="text-sm text-muted-foreground">{t("advanced_config_hint")}</p>
            )}
            {detail.fields.map((field) => {
              const id = `provider-field-${field.key}`;
              const hintKey = FIELD_HINT_KEY[field.key];
              const hintId = hintKey ? `${id}-hint` : undefined;
              return (
                <div key={field.key} className="flex flex-col gap-1.5">
                  <label htmlFor={id} className="text-sm font-medium">
                    {fieldLabel(t, field)}
                  </label>
                  <Input
                    id={id}
                    name={field.key}
                    autoComplete="off"
                    type={field.type === "number" ? "number" : field.type === "url" ? "url" : "text"}
                    className={field.type === "number" ? "w-32" : undefined}
                    value={unit.value.advanced[field.key] ?? ""}
                    onChange={(e) => {
                      const next = e.target.value;
                      unit.setValue((prev) => ({ ...prev, advanced: { ...prev.advanced, [field.key]: next } }));
                    }}
                    placeholder={fieldPlaceholder(t, field)}
                    aria-describedby={hintId}
                  />
                  {hintKey && (
                    <p id={hintId} className="text-sm text-muted-foreground">
                      {t(hintKey)}
                    </p>
                  )}
                </div>
              );
            })}
          </CollapsibleContent>
        </Collapsible>
      </div>
    </DetailPane>
  );
}
