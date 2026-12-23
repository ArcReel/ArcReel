import { FileRowsSkeleton } from "../../shared/StudioSkeleton";
import { useState } from "react";
import { AlertTriangle, CircleCheck, Search } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { MarketMediaType } from "@/app-routes";
import { InputGroup, InputGroupAddon, InputGroupInput } from "@/components/ui/input-group";
import { Button } from "@/components/ui/button";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import type { MarketEntry, MarketEntryAggregate, MarketSourceInfo } from "@/types";
import { formatRelativeTime } from "@/utils/date-format";
import { AgentChoice } from "../agent/AgentChoice";
import { MarketEntryCard } from "./MarketEntryCard";
import { aggregateKey } from "./market-keys";
import { SourceStatusDot } from "./market-source-status";

const MEDIA_FILTERS = [
  { id: "all", labelKey: "market_media_all" },
  { id: "image", labelKey: "media_type_image" },
  { id: "video", labelKey: "media_type_video" },
] as const;

type MediaFilter = (typeof MEDIA_FILTERS)[number]["id"];

function matchesQuery(entry: MarketEntry, query: string): boolean {
  if (!query) return true;
  const haystack = `${entry.title ?? ""}\n${entry.name}\n${entry.slug}\n${entry.author}\n${entry.description ?? ""}`.toLocaleLowerCase();
  return haystack.includes(query.toLocaleLowerCase());
}

export function MarketBrowseTab({
  officialEnabled,
  initialKind,
  initialMedia,
  sources,
  entries,
  failed,
  aggregates,
  refreshingIds,
  onOpen,
  onOpenEndpoint,
  onConfigureProxy,
}: {
  officialEnabled: boolean;
  initialKind: "skill" | "endpoint";
  initialMedia: MarketMediaType | null;
  sources: MarketSourceInfo[];
  entries: MarketEntry[] | null;
  failed: boolean;
  aggregates: ReadonlyMap<string, MarketEntryAggregate>;
  refreshingIds: ReadonlySet<number>;
  onOpen: (entry: MarketEntry) => void;
  onOpenEndpoint: (endpointKey: string) => void;
  onConfigureProxy: () => void;
}) {
  const { t, i18n } = useTranslation("dashboard");
  const [query, setQuery] = useState("");
  const [hiddenSourceIds, setHiddenSourceIds] = useState<ReadonlySet<number>>(new Set());
  const [onlyInstalled, setOnlyInstalled] = useState(false);
  const [kind, setKind] = useState(initialKind);
  const [selectedSort, setSort] = useState<string>();
  const sort = officialEnabled ? selectedSort ?? "popular" : "name";
  const [mediaFilter, setMediaFilter] = useState<MediaFilter>(initialMedia ?? "all");

  const enabled = sources.filter((source) => source.is_enabled);
  const failing = enabled.filter((source) => source.status !== "ok" && source.status !== "never_fetched");
  const showProxyHelp = failing.some((source) =>
    source.kind === "official" && source.status === "unreachable" &&
    (!source.last_error || /request failed|timed out|ConnectError/i.test(source.last_error)),
  );
  const sourcesById = new Map(sources.map((source) => [source.id, source]));
  const available = (entries ?? []).filter((entry) => sourcesById.get(entry.source_id)?.is_enabled === true);
  const trimmedQuery = query.trim();
  const matching = available.filter(
    (entry) =>
      !hiddenSourceIds.has(entry.source_id) &&
      matchesQuery(entry, trimmedQuery) &&
      (entry.type !== "endpoint" || mediaFilter === "all" || entry.media_type === mediaFilter) &&
      (!onlyInstalled || !!entry.installation || !!entry.installed_anywhere),
  );
  const other = kind === "skill" ? "endpoint" : "skill";
  const counts = {
    skill: available.filter(entry => entry.type === "skill").length,
    endpoint: available.filter(entry => entry.type === "endpoint").length,
  };
  const total = counts[kind];
  const visible = matching.filter((entry) => entry.type === kind).sort((a, b) => {
    const left = aggregates.get(aggregateKey(a.source_id, a.slug));
    const right = aggregates.get(aggregateKey(b.source_id, b.slug));
    const byName = (a.title || a.name).localeCompare(b.title || b.name, i18n.language);
    const byRating = (right?.rating_average ?? 0) - (left?.rating_average ?? 0);
    if (sort === "popular") return (right?.installs ?? 0) - (left?.installs ?? 0) || byRating || byName;
    if (sort === "rating") {
      const x = left?.rating_count ?? 0;
      const y = right?.rating_count ?? 0;
      if (x >= 3 && y >= 3) return byRating || y - x || byName;
      return Number(y >= 3) - Number(x >= 3) || byName;
    }
    return byName;
  });

  return (
    <div className="flex flex-col gap-4">
      {failing.length > 0 && (
        <div role="status" className="flex items-start gap-2 rounded-md bg-warn/10 px-3 py-2 text-sm text-warn">
          <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
          <div className="flex min-w-0 flex-col gap-0.5">
            <p className="font-medium">{t("market_failing_title")}</p>
            {showProxyHelp && (
              <div className="my-1 flex flex-wrap items-center gap-2">
                <p>{t("market_proxy_guidance")}</p>
                <Button size="sm" variant="outline" onClick={onConfigureProxy}>
                  {t("market_configure_proxy")}
                </Button>
              </div>
            )}
            {failing.map((source) => {
              const snapshotTime = formatRelativeTime(source.fetched_at, i18n.language);
              const status = t(`market_status_${source.status}`);
              return (
                <p key={source.id} className={showProxyHelp ? "wrap-anywhere text-xs text-muted-foreground" : "wrap-anywhere"}>
                  {source.display_name}
                  {source.last_error
                    ? t("market_banner_detail", { status, error: source.last_error })
                    : t("market_banner_detail_no_error", { status })}
                  {snapshotTime !== null && t("market_banner_snapshot", { time: snapshotTime })}
                </p>
              );
            })}
          </div>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <SegmentedControl
          label={t("market_type")}
          value={kind}
          options={[
            { value: "skill", label: t("market_skills"), meta: entries && `· ${counts.skill}` },
            { value: "endpoint", label: t("market_endpoints"), meta: entries && `· ${counts.endpoint}` },
          ]}
          onChange={setKind}
        />
        <InputGroup className="min-w-48 flex-1">
          <InputGroupAddon>
            <Search aria-hidden />
          </InputGroupAddon>
          <InputGroupInput
            type="search"
            aria-label={t("market_search_label")}
            placeholder={t("market_search_placeholder")}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </InputGroup>
        {officialEnabled && <AgentChoice inline label={t("market_sort")} value={sort} onChange={setSort}
          items={["popular", "rating", "name"].map((value) => ({ value, label: t(`market_sort_${value}`) }))} />}
        <Button variant="outline" aria-pressed={onlyInstalled} title={t("market_only_installed")}
          onClick={() => setOnlyInstalled(!onlyInstalled)}
          className="aria-pressed:border-primary/30 aria-pressed:bg-primary/10 aria-pressed:text-primary">
          <CircleCheck aria-hidden />{t("market_installed")}
        </Button>
      </div>
      {(kind === "endpoint" || enabled.length > 1) && <div className="flex flex-wrap items-center gap-3">
        {kind === "endpoint" && <SegmentedControl
          label={t("market_media_filter_label")}
          options={MEDIA_FILTERS.map(({ id, labelKey }) => ({ value: id, label: t(labelKey) }))}
          value={mediaFilter}
          onChange={setMediaFilter}
        />}
        {enabled.length > 1 && (
          <ToggleGroup
            aria-label={t("market_source_filter_label")}
            variant="outline"
            size="sm"
            multiple
            className="flex-wrap"
            value={enabled.filter((source) => !hiddenSourceIds.has(source.id)).map((source) => String(source.id))}
            onValueChange={(value: string[]) => {
              const shown = new Set(value);
              setHiddenSourceIds(
                new Set(enabled.filter((source) => !shown.has(String(source.id))).map((source) => source.id)),
              );
            }}
          >
            {enabled.map((source) => (
              <ToggleGroupItem key={source.id} value={String(source.id)}>
                <SourceStatusDot source={source} refreshing={refreshingIds.has(source.id)} />
                {source.display_name}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
        )}
      </div>}

      {entries === null ? (
        failed ? <p role="alert" className="text-sm text-muted-foreground">{t("common:load_failed")}</p> : <FileRowsSkeleton />
      ) : (
        <>
          <p className="text-sm text-muted-foreground tabular-nums">
            {visible.length === total
              ? t("market_entry_count", { count: total })
              : t("market_entry_count_filtered", { shown: visible.length, count: total })}
            {trimmedQuery && matching.some((entry) => entry.type === other) && (
              <button type="button" className="ml-3 text-primary hover:underline" onClick={() => setKind(other)}>
                {t("market_other_matches", { tab: t(other === "skill" ? "market_skills" : "market_endpoints") })}
              </button>
            )}
          </p>
          {visible.length === 0 ? (
            <p className="rounded-lg border border-dashed border-border px-4 py-12 text-center text-sm text-muted-foreground">
              {available.length === 0 ? t("market_no_entries") : t("market_no_matching_entries")}
            </p>
          ) : (
            <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,300px),1fr))] gap-3">
              {visible.map((entry) => {
                const source = sourcesById.get(entry.source_id);
                return (
                  <MarketEntryCard
                    key={`${entry.source_id}/${entry.slug}`}
                    entry={entry}
                    sourceName={source?.display_name ?? entry.source_display_name}
                    sourceKind={source?.kind ?? null}
                    aggregate={aggregates.get(aggregateKey(entry.source_id, entry.slug)) ?? null}
                    onOpen={() => onOpen(entry)}
                    onInstalledOpen={() => {
                      if (entry.installation?.endpoint_id) onOpenEndpoint(entry.installation.endpoint_key);
                    }}
                  />
                );
              })}
            </div>
          )}
        </>
      )}
    </div>
  );
}
