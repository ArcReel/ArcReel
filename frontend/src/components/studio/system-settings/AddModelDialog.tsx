import { ProviderRowsSkeleton } from "../shared/StudioSkeleton";
import { useState } from "react";
import { ArrowLeft, Plus, Store } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "wouter";
import { API, ApiRequestError } from "@/api";
import { marketSettingsPath } from "@/app-routes";
import { CatalogEntryLabel, CatalogMediaFilter, type MediaFilter } from "@/components/shared/model-config/CatalogEntryPicker";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { useCatalogEntrySearch } from "@/components/shared/model-config/useCatalogEntrySearch";
import { Button, buttonVariants } from "@/components/ui/button";
import {
  Command,
  CommandDialog,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import type {
  AddProviderModelRequest,
  BuiltinEndpointOption,
  CatalogEntryHit,
  DiscoveryFormat,
  MediaType,
  ProviderModelItem,
} from "@/types";
import { errMsg, voidCall } from "@/utils/async";
import { BuiltinEndpointSelect } from "./BuiltinEndpointSelect";
import { EndpointSelect } from "./EndpointSelect";
import { MEDIA_LABEL_KEY } from "./providerModelDisplay";

const ENDPOINT_PROMPT_CODES = new Set(["endpoint_required", "builtin_model_media_type_required"]);

interface Props {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  providerId: string;
  providerName: string;
  builtin: boolean;
  protocol?: DiscoveryFormat;
  builtinEndpointOptions?: Partial<Record<MediaType, BuiltinEndpointOption[]>>;
  models: ProviderModelItem[];
  onAdded: (model: ProviderModelItem) => void;
  onManualEntry?: (query: string) => void;
}

interface PendingEndpointStep {
  body: AddProviderModelRequest;
  needsMedia: boolean;
  mediaType?: MediaType;
  endpoint: string;
}

export function AddModelDialog({ open, onOpenChange, providerName, ...rest }: Props) {
  const { t } = useTranslation("dashboard");
  return (
    <CommandDialog
      open={open}
      onOpenChange={onOpenChange}
      title={t("pm_add_title", { name: providerName })}
      description={t("pm_add_description")}
    >
      {open && <AddModelBody {...rest} onClose={() => onOpenChange(false)} />}
    </CommandDialog>
  );
}

function detailMediaType(detail: unknown): MediaType | undefined {
  if (!detail || typeof detail !== "object" || !("media_type" in detail)) return undefined;
  const value = (detail as { media_type?: unknown }).media_type;
  return typeof value === "string" && value in MEDIA_LABEL_KEY ? (value as MediaType) : undefined;
}

function firstBuiltinMedia(
  options: Partial<Record<MediaType, BuiltinEndpointOption[]>> | undefined,
  preferred?: MediaType,
): MediaType | undefined {
  if (!options) return preferred;
  if (preferred && (options[preferred]?.length ?? 0) > 0) return preferred;
  return (Object.keys(options) as MediaType[]).find((key) => (options[key]?.length ?? 0) > 0) ?? preferred;
}

function AddModelBody({
  providerId,
  builtin,
  protocol,
  builtinEndpointOptions,
  models,
  onAdded,
  onManualEntry,
  onClose,
}: Omit<Props, "open" | "onOpenChange" | "providerName"> & { onClose: () => void }) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [advanced, setAdvanced] = useState(false);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<MediaFilter>("all");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pendingStep, setPendingStep] = useState<PendingEndpointStep | null>(null);
  const search = useCatalogEntrySearch(query, filter === "all" ? undefined : filter);
  const trimmed = query.trim();
  const needle = trimmed.toLowerCase();

  const run = async (action: () => Promise<ProviderModelItem>, fallbackBody?: AddProviderModelRequest) => {
    setBusy(true);
    setError(null);
    try {
      const model = await action();
      onClose();
      onAdded(model);
    } catch (err) {
      if (
        fallbackBody &&
        err instanceof ApiRequestError &&
        err.code &&
        ENDPOINT_PROMPT_CODES.has(err.code)
      ) {
        const needsMedia = err.code === "builtin_model_media_type_required";
        const preferredMedia = fallbackBody.media_type ?? detailMediaType(err.detail);
        const initialMedia = builtin
          ? firstBuiltinMedia(builtinEndpointOptions, preferredMedia)
          : preferredMedia;
        const builtinChoices = initialMedia ? (builtinEndpointOptions?.[initialMedia] ?? []) : [];
        setPendingStep({
          body: fallbackBody,
          needsMedia,
          mediaType: initialMedia,
          endpoint: builtin && builtinChoices.length === 1 ? builtinChoices[0].key : "",
        });
        setError(null);
      } else {
        setError(errMsg(err));
      }
    } finally {
      setBusy(false);
    }
  };
  const add = (body: AddProviderModelRequest) =>
    voidCall(run(async () => (await API.addProviderModel(providerId, body)).model, body));

  if (pendingStep) {
    const builtinMediaTypes = (Object.keys(builtinEndpointOptions ?? {}) as MediaType[]).filter(
      (key) => (builtinEndpointOptions?.[key]?.length ?? 0) > 0,
    );
    const activeMedia = pendingStep.mediaType;
    const builtinChoices = activeMedia ? (builtinEndpointOptions?.[activeMedia] ?? []) : [];
    const canConfirm = !busy && Boolean(pendingStep.endpoint) && (!builtin || Boolean(activeMedia));

    return (
      <div className="flex flex-col gap-4 p-4">
        <div className="flex items-center gap-2">
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            disabled={busy}
            aria-label={t("pm_add_back")}
            onClick={() => {
              setPendingStep(null);
              setError(null);
            }}
          >
            <ArrowLeft aria-hidden />
          </Button>
          <div className="min-w-0 flex-1">
            <div className="text-sm font-medium">{t("pm_add_select_endpoint_title")}</div>
            <TruncatedText text={pendingStep.body.model_id} className="font-mono text-xs text-muted-foreground" />
          </div>
        </div>

        <p className="text-xs leading-relaxed text-muted-foreground">
          {t(pendingStep.needsMedia ? "pm_add_select_media_hint" : "pm_add_select_endpoint_hint")}
        </p>

        {builtin && builtinMediaTypes.length > 1 && (
          <div className="flex flex-col gap-1.5">
            <span className="text-xs font-medium text-muted-foreground">{t("pm_info_media_type")}</span>
            <ToggleGroup
              aria-label={t("pm_info_media_type")}
              variant="outline"
              size="sm"
              value={activeMedia ? [activeMedia] : []}
              onValueChange={(next: string[]) => {
                const picked = next[0] as MediaType | undefined;
                if (!picked || picked === activeMedia) return;
                const choices = builtinEndpointOptions?.[picked] ?? [];
                setError(null);
                setPendingStep({
                  ...pendingStep,
                  mediaType: picked,
                  endpoint: choices.length === 1 ? choices[0].key : "",
                });
              }}
            >
              {builtinMediaTypes.map((type) => (
                <ToggleGroupItem key={type} value={type}>
                  {t(MEDIA_LABEL_KEY[type])}
                </ToggleGroupItem>
              ))}
            </ToggleGroup>
          </div>
        )}

        <div className="flex flex-col gap-1.5">
          <span className="text-xs font-medium text-muted-foreground">{t("endpoint_label")}</span>
          {builtin ? (
            builtinChoices.length > 0 ? (
              <BuiltinEndpointSelect
                value={pendingStep.endpoint}
                options={builtinChoices}
                onChange={(endpoint) => {
                  setError(null);
                  setPendingStep({ ...pendingStep, endpoint });
                }}
              />
            ) : (
              <p className="text-xs text-muted-foreground">{t("pm_add_no_builtin_endpoints")}</p>
            )
          ) : (
            <EndpointSelect
              aria-label={t("endpoint_label")}
              protocol={protocol ?? "openai"}
              mediaType={activeMedia}
              value={pendingStep.endpoint}
              disabled={busy}
              onChange={(endpoint) => {
                setError(null);
                setPendingStep({ ...pendingStep, endpoint });
              }}
            />
          )}
        </div>

        {error && (
          <p role="alert" className="text-sm wrap-break-word text-destructive">
            {t("pm_add_failed", { message: error })}
          </p>
        )}

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3">
          {!builtin ? (
            <Link
              href={marketSettingsPath("browse", { type: "endpoint", media: activeMedia })}
              onClick={onClose}
              className={buttonVariants({ variant: "link", size: "sm" })}
            >
              <Store aria-hidden data-icon="inline-start" />
              {t("cp_endpoint_from_market")}
            </Link>
          ) : (
            <span />
          )}
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={() => {
                setPendingStep(null);
                setError(null);
              }}
            >
              {t("pm_add_back")}
            </Button>
            <Button
              type="button"
              size="sm"
              disabled={!canConfirm}
              onClick={() =>
                voidCall(
                  run(async () =>
                    (
                      await API.addProviderModel(providerId, {
                        ...pendingStep.body,
                        ...(activeMedia ? { media_type: activeMedia } : {}),
                        endpoint: pendingStep.endpoint,
                      })
                    ).model,
                  ),
                )
              }
            >
              {busy ? t("pm_add_adding") : t("pm_add_confirm_endpoint")}
            </Button>
          </div>
        </div>
      </div>
    );
  }

  const disabledModels = builtin
    ? models.filter(
        (m) =>
          m.official &&
          !m.enabled &&
          m.min_app_version_satisfied &&
          (filter === "all" || m.media_type === filter) &&
          (!needle ||
            m.api_model_name.toLowerCase().includes(needle) ||
            (m.display_name ?? "").toLowerCase().includes(needle)),
      )
    : [];
  const added = (entry: CatalogEntryHit) =>
    models.some(
      (m) =>
        m.api_model_name === entry.name && m.media_type === entry.media_type && (m.enabled || !m.official),
    );

  return (
    <Command shouldFilter={false} loop>
      <CommandInput
        value={query}
        onValueChange={(next) => {
          setQuery(next);
          setError(null);
        }}
        placeholder={t("pm_add_search")}
        aria-label={t("pm_add_search")}
      />
      <div className="flex flex-wrap items-center justify-between">
        <CatalogMediaFilter value={filter} onChange={setFilter} />
        <Button variant="ghost" size="sm" aria-pressed={advanced} onClick={() => setAdvanced(!advanced)}>
          {t("settings_subnav_advanced")} · {t("pm_add_group_catalog")}
        </Button>
      </div>
      {error && (
        <p role="alert" className="px-3 pb-2 text-sm wrap-break-word text-destructive">
          {t("pm_add_failed", { message: error })}
        </p>
      )}
      <CommandList label={t("pm_add_title_short")} className="max-h-[50dvh]" aria-busy={busy || !search.settled}>
        {advanced && search.settled && search.error === null && <CommandEmpty>{t("pm_add_empty")}</CommandEmpty>}
        {disabledModels.length > 0 && (
          <CommandGroup heading={t("pm_add_group_disabled")}>
            {disabledModels.map((model) => (
              <CommandItem
                key={model.model_id}
                value={`disabled:${model.model_id}`}
                disabled={busy}
                onSelect={() =>
                  voidCall(run(() => API.setProviderModelEnabled(providerId, model.model_id, true)))
                }
              >
                <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                  <TruncatedText text={model.display_name ?? model.model_id} focusable={false} />
                  <span className="flex min-w-0 gap-1 text-xs text-muted-foreground">
                    <TruncatedText text={model.api_model_name} focusable={false} className="font-mono" />
                    <span className="shrink-0">· {t(MEDIA_LABEL_KEY[model.media_type])}</span>
                  </span>
                </span>
                <span className="shrink-0 text-xs text-muted-foreground">{t("pm_add_enable")}</span>
              </CommandItem>
            ))}
          </CommandGroup>
        )}
        {trimmed && (
          <CommandGroup heading={t("pm_add_group_by_id")}>
            <CommandItem
              value={`id:${trimmed}`}
              disabled={busy}
              onSelect={() => add({ model_id: trimmed, ...(filter === "all" ? {} : { media_type: filter }) })}
            >
              <Plus aria-hidden />
              <TruncatedText text={t("pm_add_by_id", { id: trimmed })} focusable={false} />
            </CommandItem>
          </CommandGroup>
        )}
        {advanced && search.error === null &&
          search.entries !== null &&
          search.entries.length > 0 && (
            <CommandGroup heading={t("pm_add_group_catalog")}>
              {search.entries.map((entry) => {
                const already = added(entry);
                return (
                  <CommandItem
                    key={`${entry.maker}/${entry.name}/${entry.media_type}`}
                    value={`entry:${entry.maker}/${entry.name}/${entry.media_type}`}
                    disabled={busy || already || !search.settled}
                    onSelect={() =>
                      add({
                        model_id: entry.name,
                        media_type: entry.media_type,
                        entry_binding: `${entry.maker}/${entry.name}`,
                      })
                    }
                  >
                    <CatalogEntryLabel entry={entry} />
                    {already && <span className="shrink-0 text-xs text-muted-foreground">{t("pm_add_added")}</span>}
                  </CommandItem>
                );
              })}
            </CommandGroup>
          )}
      </CommandList>
      {advanced && search.error !== null && (
        <div role="alert" className="flex flex-col items-start gap-2 border-t border-border px-3 py-3 text-sm">
          <p>{t("catalog_picker_load_failed")}</p>
          <details className="text-xs text-muted-foreground">
            <summary>{t("catalog_picker_error_details")}</summary>
            {search.error}
          </details>
          <Button variant="outline" size="sm" onClick={search.retry}>
            {t("common:retry")}
          </Button>
        </div>
      )}
      {busy && (
        <ProviderRowsSkeleton rows={1} />
      )}
      {advanced && onManualEntry && (
        <div className="flex items-center gap-2 border-t border-border px-3 py-2 text-sm">
          <span className="text-muted-foreground">{t("pm_add_manual_prompt")}</span>
          <Button variant="ghost" size="sm" className="ml-auto" disabled={busy} onClick={() => onManualEntry(trimmed)}>
            <Plus aria-hidden data-icon="inline-start" />
            {t("pm_add_manual")}
          </Button>
        </div>
      )}
    </Command>
  );
}
