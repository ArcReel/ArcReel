import { useEffect, useId, useState } from "react";
import { AlertTriangle, Link2, Loader2, Search, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { CatalogEntryPicker } from "@/components/shared/CatalogEntryPicker";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { InputGroup, InputGroupAddon, InputGroupButton, InputGroupInput } from "@/components/ui/input-group";
import { useEndpointCatalogStore } from "@/stores/endpoint-catalog-store";
import type {
  CatalogEntryHit,
  DiscoveryFormat,
  DiscoveryWarning,
  FetchedProviderModel,
  FetchProviderModelsResponse,
  MediaType,
} from "@/types";
import { errMsg, voidCall } from "@/utils/async";
import { EndpointSelect } from "./EndpointSelect";
import { MEDIA_LABEL_KEY } from "./providerModelDisplay";

export interface FetchSelection {
  model: FetchedProviderModel;
  mediaType: MediaType;
  endpoint: string | null;
  binding: CatalogEntryHit | null;
}

interface Props {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  providerName: string;
  load: (signal: AbortSignal) => Promise<FetchProviderModelsResponse>;
  isAdded: (model: FetchedProviderModel) => boolean;
  protocol?: DiscoveryFormat;
  onAdd: (selections: FetchSelection[]) => Promise<(string | null)[]>;
}

export function FetchModelsDialog({ open, onOpenChange, ...rest }: Props) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent size={rest.protocol ? "xl" : "lg"}>
        {open && <FetchModelsBody {...rest} onClose={() => onOpenChange(false)} />}
      </DialogContent>
    </Dialog>
  );
}

type LoadState =
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "not_applicable"; reason: string | null }
  | { status: "ready"; models: FetchedProviderModel[]; warnings: DiscoveryWarning[] };

type DiscoveryGroup = "official" | "catalog_matched" | "unlisted";
type MediaFilter = "all" | MediaType;

const MEDIA_FILTER_OPTIONS: readonly MediaFilter[] = ["all", "text", "image", "video", "audio"];

interface RowState {
  checked: boolean;
  endpoint: string | null;
  binding: CatalogEntryHit | null;
  error: string | null;
}

function rowKey(model: FetchedProviderModel): string {
  return `${model.model_id}\u0000${model.model_key ?? ""}`;
}

function initialRows(models: FetchedProviderModel[]): Record<string, RowState> {
  return Object.fromEntries(
    models.map((m) => [rowKey(m), { checked: m.recognized, endpoint: m.endpoint, binding: null, error: null }]),
  );
}

function discoveryGroupOf(model: FetchedProviderModel): DiscoveryGroup {
  if (model.model_key !== null) return "official";
  if (model.matched_entry !== null) return "catalog_matched";
  if (model.recognized) return "official";
  return "unlisted";
}

function matchesSearch(model: FetchedProviderModel, row: RowState | undefined, normalizedQuery: string): boolean {
  if (!normalizedQuery) return true;
  const candidates = [
    model.model_id,
    model.display_name,
    model.matched_entry?.display_name,
    row?.binding?.display_name,
  ];
  return candidates.some((text) => text?.toLowerCase().includes(normalizedQuery));
}

function FetchModelsBody({
  providerName,
  load,
  isAdded,
  protocol,
  onAdd,
  onClose,
}: Omit<Props, "open" | "onOpenChange"> & { onClose: () => void }) {
  const { t } = useTranslation(["dashboard", "common"]);
  const endpointToMediaType = useEndpointCatalogStore((s) => s.endpointToMediaType);
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState<LoadState>({ status: "loading" });
  const [rows, setRows] = useState<Record<string, RowState>>({});
  const [adding, setAdding] = useState(false);
  const [picking, setPicking] = useState<FetchedProviderModel | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [mediaFilter, setMediaFilter] = useState<MediaFilter>("all");

  useEffect(() => {
    const controller = new AbortController();
    setState({ status: "loading" });
    setSearchQuery("");
    setMediaFilter("all");
    voidCall(
      load(controller.signal)
        .then((res) => {
          if (controller.signal.aborted) return;
          if (res.not_applicable) {
            setState({ status: "not_applicable", reason: res.reason });
            return;
          }
          setRows(initialRows(res.models));
          setState({ status: "ready", models: res.models, warnings: res.warnings ?? [] });
        })
        .catch((err: unknown) => {
          if (!controller.signal.aborted) setState({ status: "error", message: errMsg(err) });
        }),
    );
    return () => controller.abort();
  }, [attempt, load]);

  const updateRow = (model: FetchedProviderModel, patch: Partial<RowState>) =>
    setRows((prev) => ({ ...prev, [rowKey(model)]: { ...prev[rowKey(model)], ...patch } }));

  const mediaOf = (model: FetchedProviderModel, row: RowState | undefined): MediaType =>
    row?.binding?.media_type ?? model.media_type;

  const bind = (model: FetchedProviderModel, binding: CatalogEntryHit | null) => {
    const row = rows[rowKey(model)];
    const media = binding?.media_type ?? model.media_type;
    let endpoint = row.endpoint;
    if (protocol && endpoint && endpointToMediaType[endpoint] !== media) {
      endpoint = model.endpoint_by_media_type?.[media] ?? endpoint;
    }
    updateRow(model, { binding, endpoint, checked: binding ? true : row.checked });
  };

  const fetched = state.status === "ready" ? state.models : [];
  const warnings = state.status === "ready" ? state.warnings : [];
  const models = fetched.filter((m) => !isAdded(m));
  const alreadyAdded = fetched.length - models.length;
  const selected = models.filter((m) => rows[rowKey(m)]?.checked);

  const normalizedQuery = searchQuery.trim().toLowerCase();
  const mediaCounts: Record<MediaFilter, number> = {
    all: models.length,
    text: 0,
    image: 0,
    video: 0,
    audio: 0,
  };
  for (const model of models) {
    mediaCounts[mediaOf(model, rows[rowKey(model)])] += 1;
  }

  const visibleModels = models.filter((model) => {
    const row = rows[rowKey(model)];
    if (!matchesSearch(model, row, normalizedQuery)) return false;
    if (mediaFilter !== "all" && mediaOf(model, row) !== mediaFilter) return false;
    return true;
  });
  const visibleSelectedCount = visibleModels.filter((m) => rows[rowKey(m)]?.checked).length;
  const hiddenSelectedCount = selected.length - visibleSelectedCount;

  const add = async () => {
    setAdding(true);
    try {
      const selections = selected.map((model) => {
        const row = rows[rowKey(model)];
        return { model, mediaType: mediaOf(model, row), endpoint: row.endpoint, binding: row.binding };
      });
      const errors = await onAdd(selections);
      if (errors.every((e) => e === null)) {
        onClose();
        return;
      }
      const visibleKeySet = new Set(visibleModels.map((m) => rowKey(m)));
      const hasHiddenError = selections.some((s, i) => errors[i] !== null && !visibleKeySet.has(rowKey(s.model)));
      setRows((prev) => {
        const next = { ...prev };
        selections.forEach((s, i) => {
          const error = errors[i] ?? null;
          next[rowKey(s.model)] = { ...next[rowKey(s.model)], checked: error !== null, error };
        });
        return next;
      });
      if (hasHiddenError) {
        setSearchQuery("");
        setMediaFilter("all");
      }
    } catch (err) {
      const visibleKeySet = new Set(visibleModels.map((m) => rowKey(m)));
      const hasHiddenError = selected.some((model) => !visibleKeySet.has(rowKey(model)));
      setRows((prev) => {
        const next = { ...prev };
        for (const model of selected) next[rowKey(model)] = { ...next[rowKey(model)], error: errMsg(err) };
        return next;
      });
      if (hasHiddenError) {
        setSearchQuery("");
        setMediaFilter("all");
      }
    } finally {
      setAdding(false);
    }
  };

  const officialModels = visibleModels.filter((m) => discoveryGroupOf(m) === "official");
  const catalogMatchedModels = visibleModels.filter((m) => discoveryGroupOf(m) === "catalog_matched");
  const unlistedModels = visibleModels.filter((m) => discoveryGroupOf(m) === "unlisted");

  const renderRow = (model: FetchedProviderModel) => {
    const row = rows[rowKey(model)];
    if (!row) return null;
    const media = mediaOf(model, row);
    const entryName = row.binding?.display_name ?? model.matched_entry?.display_name;
    const unpriced = !model.recognized && !row.binding && !model.matched_entry?.priced;
    return (
      <FetchedRow
        key={rowKey(model)}
        model={model}
        row={row}
        media={media}
        entryName={entryName}
        unpriced={unpriced}
        protocol={protocol}
        disabled={adding}
        onCheck={(checked) => updateRow(model, { checked })}
        onEndpoint={(endpoint) => updateRow(model, { endpoint })}
        onPickEntry={() => setPicking(model)}
        onClearEntry={() => bind(model, null)}
      />
    );
  };

  return (
    <>
      <DialogHeader>
        <DialogTitle>{t("pm_fetch_title", { name: providerName })}</DialogTitle>
        <DialogDescription>
          {models.length > 0 ? t("pm_fetch_description") : t("pm_fetch_description_idle")}
        </DialogDescription>
      </DialogHeader>
      <DialogBody aria-busy={state.status === "loading"}>
        <div className="flex flex-col gap-4">
          {state.status === "loading" && (
            <p className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 aria-hidden className="size-4 animate-spin text-primary" />
              {t("pm_fetch_loading")}
            </p>
          )}
          {state.status === "error" && (
            <div role="alert" className="flex flex-col items-start gap-2 text-sm">
              <p>{t("pm_fetch_failed")}</p>
              <details className="text-xs text-muted-foreground">
                <summary>{t("catalog_picker_error_details")}</summary>
                <span className="wrap-break-word">{state.message}</span>
              </details>
              <Button variant="outline" size="sm" onClick={() => setAttempt((n) => n + 1)}>
                {t("common:retry")}
              </Button>
            </div>
          )}
          {state.status === "not_applicable" && (
            <p className="text-sm text-muted-foreground">{state.reason ?? t("discovery_not_applicable")}</p>
          )}
          {warnings.length > 0 && (
            <div
              role="status"
              className="flex items-start gap-2 rounded-lg border border-warn/40 bg-warn/10 px-3 py-2 text-xs text-foreground"
            >
              <AlertTriangle aria-hidden className="mt-0.5 size-4 shrink-0 text-warn" />
              <div className="flex min-w-0 flex-1 flex-col gap-1">
                <p className="font-medium">{t("pm_fetch_partial_warning_title")}</p>
                <ul className="flex flex-col gap-0.5 text-muted-foreground">
                  {warnings.map((w) => (
                    <li key={`${w.location}-${w.error_code}`} className="wrap-break-word">
                      {w.message}
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          )}
          {state.status === "ready" && models.length === 0 && (
            <p className="text-sm text-muted-foreground">
              {alreadyAdded > 0 ? t("pm_fetch_all_added") : t("pm_fetch_none")}
            </p>
          )}
          {state.status === "ready" && models.length > 0 && (
            <div className="flex flex-col gap-2">
              <InputGroup>
                <InputGroupAddon align="inline-start">
                  <Search aria-hidden />
                </InputGroupAddon>
                <InputGroupInput
                  value={searchQuery}
                  spellCheck={false}
                  aria-label={t("pm_fetch_search_placeholder")}
                  placeholder={t("pm_fetch_search_placeholder")}
                  onChange={(e) => setSearchQuery(e.target.value)}
                />
                {searchQuery.length > 0 && (
                  <InputGroupAddon align="inline-end">
                    <InputGroupButton
                      size="icon-xs"
                      aria-label={t("pm_fetch_search_clear")}
                      onClick={() => setSearchQuery("")}
                    >
                      <X aria-hidden />
                    </InputGroupButton>
                  </InputGroupAddon>
                )}
              </InputGroup>
              <div role="group" aria-label={t("pm_fetch_media_filter_label")} className="flex flex-wrap items-center gap-1.5">
                {MEDIA_FILTER_OPTIONS.map((option) => {
                  const active = mediaFilter === option;
                  const label = option === "all" ? t("pm_fetch_media_all") : t(MEDIA_LABEL_KEY[option]);
                  return (
                    <Button
                      key={option}
                      type="button"
                      size="sm"
                      variant={active ? "secondary" : "outline"}
                      aria-pressed={active}
                      onClick={() => setMediaFilter(option)}
                    >
                      <span>{label}</span>
                      <span className="text-muted-foreground tabular-nums">{mediaCounts[option]}</span>
                    </Button>
                  );
                })}
              </div>
            </div>
          )}
          {hiddenSelectedCount > 0 && (
            <p
              role="status"
              className="rounded-lg border border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground"
            >
              {t("pm_fetch_hidden_selected", { count: hiddenSelectedCount })}
            </p>
          )}
          {state.status === "ready" && models.length > 0 && visibleModels.length === 0 && (
            <div className="flex flex-col items-start gap-2 rounded-lg border border-dashed border-border px-4 py-6 text-sm text-muted-foreground">
              <p>{t("pm_fetch_filter_empty")}</p>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => {
                  setSearchQuery("");
                  setMediaFilter("all");
                }}
              >
                {t("pm_fetch_filter_reset")}
              </Button>
            </div>
          )}
          {officialModels.length > 0 && (
            <FetchGroup title={t("pm_fetch_group_official")} count={officialModels.length}>
              {officialModels.map(renderRow)}
            </FetchGroup>
          )}
          {catalogMatchedModels.length > 0 && (
            <FetchGroup
              title={t("pm_fetch_group_catalog_matched")}
              count={catalogMatchedModels.length}
              hint={t("pm_fetch_group_catalog_matched_hint")}
            >
              {catalogMatchedModels.map(renderRow)}
            </FetchGroup>
          )}
          {unlistedModels.length > 0 && (
            <FetchGroup
              title={t("pm_fetch_group_unlisted")}
              count={unlistedModels.length}
              hint={t("pm_fetch_group_unlisted_hint")}
            >
              {unlistedModels.map(renderRow)}
            </FetchGroup>
          )}
          {models.length > 0 && alreadyAdded > 0 && (
            <p className="text-xs text-muted-foreground">{t("pm_fetch_already_added", { count: alreadyAdded })}</p>
          )}
        </div>
      </DialogBody>
      <DialogFooter>
        <Button variant="outline" disabled={adding} onClick={onClose}>
          {models.length === 0 ? t("common:close") : t("common:cancel")}
        </Button>
        {models.length > 0 && (
          <Button disabled={selected.length === 0 || adding} onClick={() => voidCall(add())}>
            {adding && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
            {t("pm_fetch_add", { count: selected.length })}
          </Button>
        )}
      </DialogFooter>
      {picking && (
        <CatalogEntryPicker
          open
          onOpenChange={(next) => {
            if (!next) setPicking(null);
          }}
          mediaType={picking.media_type}
          title={t("pm_fetch_match_title", { name: picking.model_id })}
          onSelect={(entry) => bind(picking, entry)}
        />
      )}
    </>
  );
}

function FetchGroup({
  title,
  count,
  hint,
  children,
}: {
  title: string;
  count: number;
  hint?: string;
  children: React.ReactNode;
}) {
  const headingId = useId();
  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-1.5">
      <div className="flex flex-col gap-0.5">
        <h3 id={headingId} className="text-sm font-medium">
          {title}
          <span className="ml-1.5 text-muted-foreground tabular-nums">{count}</span>
        </h3>
        {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
      </div>
      <ul className="flex flex-col divide-y divide-border/60 rounded-lg border border-border">{children}</ul>
    </section>
  );
}

function FetchedRow({
  model,
  row,
  media,
  entryName,
  unpriced,
  protocol,
  disabled,
  onCheck,
  onEndpoint,
  onPickEntry,
  onClearEntry,
}: {
  model: FetchedProviderModel;
  row: RowState;
  media: MediaType;
  entryName: string | undefined;
  unpriced: boolean;
  protocol: DiscoveryFormat | undefined;
  disabled: boolean;
  onCheck: (checked: boolean) => void;
  onEndpoint: (endpoint: string) => void;
  onPickEntry: () => void;
  onClearEntry: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const checkboxId = useId();
  return (
    <li className="flex flex-col gap-1 px-3 py-2">
      <div className="flex items-center gap-3">
        <Checkbox id={checkboxId} checked={row.checked} disabled={disabled} onCheckedChange={onCheck} />
        <label htmlFor={checkboxId} className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span className="font-mono text-sm break-all">{model.model_id}</span>
          <TruncatedText
            className="text-xs text-muted-foreground"
            text={
              entryName
                ? t("pm_fetch_entry_media", { name: entryName, media: t(MEDIA_LABEL_KEY[media]) })
                : t(MEDIA_LABEL_KEY[media])
            }
          />
        </label>
        {!model.recognized &&
          (row.binding ? (
            <Button
              variant="ghost"
              size="icon-sm"
              disabled={disabled}
              aria-label={t("pm_fetch_match_clear", { name: model.model_id })}
              onClick={onClearEntry}
            >
              <X aria-hidden />
            </Button>
          ) : (
            <Button
              variant="ghost"
              size="sm"
              disabled={disabled}
              aria-label={t("pm_fetch_match_for", { name: model.model_id })}
              onClick={onPickEntry}
            >
              <Link2 aria-hidden data-icon="inline-start" />
              {t("pm_fetch_match")}
            </Button>
          ))}
        {protocol && row.endpoint !== null && (
          <div className="w-56 shrink-0">
            <EndpointSelect
              compact
              aria-label={t("pm_fetch_endpoint_for", { name: model.model_id })}
              value={row.endpoint}
              onChange={onEndpoint}
              protocol={protocol}
              disabled={disabled}
            />
          </div>
        )}
      </div>
      {unpriced && <p className="pl-7 text-xs text-warn">{t("pm_fetch_row_unpriced")}</p>}
      {row.error && (
        <p role="alert" className="pl-7 text-xs wrap-break-word text-destructive">
          {t("pm_fetch_add_failed", { message: row.error })}
        </p>
      )}
    </li>
  );
}
