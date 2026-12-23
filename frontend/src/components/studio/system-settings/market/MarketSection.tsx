import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useSearch } from "wouter";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { endpointSettingsPath, marketSettingsPath, parseMarketMedia, type MarketTab } from "@/app-routes";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useAppStore } from "@/stores/app-store";
import { errMsg, reportNonAbortError } from "@/utils/async";
import type {
  MarketEntry,
  MarketEntryAggregate,
  MarketSourceInfo,
  MarketSubmission,
  OfficialServiceState,
} from "@/types";
import { AgentChoice } from "../agent/AgentChoice";
import { MarketSkillDialog } from "./MarketSkillDialog";
import { MarketBrowseTab } from "./MarketBrowseTab";
import { aggregateKey } from "./market-keys";
import { MarketInstallDialog } from "./MarketInstallDialog";
import { MarketSettingsTab } from "./MarketSettingsTab";
import { MarketSharedTab } from "./MarketSharedTab";
import { OfficialServiceNotice } from "./OfficialServiceNotice";

const TABS: readonly MarketTab[] = ["browse", "shared", "settings"];

function mergeRefreshed(current: MarketSourceInfo[], updated: MarketSourceInfo[]): MarketSourceInfo[] {
  const byId = new Map(updated.map((source) => [source.id, source]));
  return current.map((source) => {
    const refreshed = byId.get(source.id);
    if (!refreshed) return source;
    return {
      ...source,
      status: refreshed.status,
      last_error: refreshed.last_error,
      fetched_at: refreshed.fetched_at,
      entry_count: refreshed.entry_count,
      index: refreshed.index,
      updated_at: refreshed.updated_at,
    };
  });
}

function entriesKey(sources: MarketSourceInfo[]): string {
  return sources
    .map((source) => [source.id, source.is_enabled, source.display_name, source.fetched_at, source.updated_at].join(":"))
    .join("|");
}

const NO_AGGREGATES: ReadonlyMap<string, MarketEntryAggregate> = new Map();

export function MarketSection() {
  const { t } = useTranslation(["dashboard", "common"]);
  const pushToast = useAppStore((s) => s.pushToast);
  const [, navigate] = useLocation();
  const search = useSearch();
  const params = new URLSearchParams(search);
  const focusProxyRef = useRef(false);
  const tabParam = params.get("tab");
  const tab = TABS.find((item) => item === tabParam) ?? "browse";
  const mediaParam = parseMarketMedia(params.get("media"));
  const initialKind = mediaParam || params.get("type") === "endpoint" ? "endpoint" : "skill";
  const [sources, setSources] = useState<MarketSourceInfo[]>([]);
  const [sourcesLoaded, setSourcesLoaded] = useState(false);
  const [entries, setEntries] = useState<MarketEntry[] | null>(null);
  const [project, setProject] = useState<string>();
  const [projects, setProjects] = useState<{ name: string; title: string }[]>([]);
  const [loadedProject, setLoadedProject] = useState<string>();
  const [entriesFailed, setEntriesFailed] = useState(false);
  const [refreshingIds, setRefreshingIds] = useState<ReadonlySet<number>>(new Set());
  const [refreshingAll, setRefreshingAll] = useState(false);
  const [installationRevision, setInstallationRevision] = useState(0);
  const [selected, setSelected] = useState<MarketEntry | null>(null);
  const [official, setOfficial] = useState<OfficialServiceState | null>(null);
  const [officialLoadError, setOfficialLoadError] = useState<string | null>(null);
  const [officialBusy, setOfficialBusy] = useState(false);
  const [aggregates, setAggregates] = useState<ReadonlyMap<string, MarketEntryAggregate>>(new Map());
  const [aggregatesRevision, setAggregatesRevision] = useState(0);
  const [submissions, setSubmissions] = useState<MarketSubmission[] | null>(null);
  const [submissionsFailed, setSubmissionsFailed] = useState(false);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    const controller = new AbortController();
    void (async () => {
      let loaded = false;
      try {
        const { sources: cached } = await API.listMarketSources({ signal: controller.signal });
        if (!mounted.current) return;
        setSources(cached);
        loaded = true;
        setSourcesLoaded(true);
        const { sources: refreshed } = await API.refreshMarketSources({ staleOnly: true, signal: controller.signal });
        if (mounted.current && refreshed.length > 0) {
          setSources((current) => mergeRefreshed(current, refreshed));
        }
      } catch (err) {
        if (mounted.current && !controller.signal.aborted) {
          if (!loaded) setEntriesFailed(true);
          pushToast(t("market_action_failed", { message: errMsg(err) }), "error");
        }
      }
    })();
    return () => {
      mounted.current = false;
      controller.abort();
    };
  }, [pushToast, t]);

  const sourcesKey = entriesKey(sources);
  useEffect(() => {
    if (!sourcesLoaded) return;
    const controller = new AbortController();
    API.listMarketEntries({ type: "all", project, signal: controller.signal })
      .then((response) => {
        if (!controller.signal.aborted) {
          setLoadedProject(project);
          setEntries(response.entries);
        }
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) {
          setEntriesFailed(true);
          pushToast(t("market_action_failed", { message: errMsg(err) }), "error");
        }
      });
    return () => controller.abort();
  }, [sourcesLoaded, sourcesKey, installationRevision, project, pushToast, t]);

  const hasSkills = entries?.some((item) => item.type === "skill") ?? false;
  useEffect(() => {
    if (!hasSkills) return;
    const controller = new AbortController();
    API.listProjects({ signal: controller.signal }).then(
      (response) => { if (!controller.signal.aborted) setProjects(response.projects); },
      (err: unknown) => {
        if (!controller.signal.aborted) pushToast(t("market_action_failed", { message: errMsg(err) }), "error");
      },
    );
    return () => controller.abort();
  }, [hasSkills, pushToast, t]);

  const officialController = useRef<AbortController | null>(null);
  const loadOfficial = useCallback(async () => {
    officialController.current?.abort();
    const controller = new AbortController();
    officialController.current = controller;
    setOfficialLoadError(null);
    try {
      const state = await API.getOfficialService({ signal: controller.signal });
      if (!controller.signal.aborted) setOfficial(state);
    } catch (err) {
      if (!controller.signal.aborted) setOfficialLoadError(errMsg(err));
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- mount 后异步拉取状态，回调内回写状态
    void loadOfficial();
    return () => officialController.current?.abort();
  }, [loadOfficial]);

  const officialEnabled = official?.enabled === true;
  useEffect(() => {
    if (!officialEnabled || !sourcesLoaded) return;
    const controller = new AbortController();
    API.listMarketEntryAggregates({ type: "all", signal: controller.signal })
      .then(({ items }) => {
        if (controller.signal.aborted) return;
        setAggregates(new Map(items.map((item) => [aggregateKey(item.source_id, item.slug), item])));
      })
      .catch((err: unknown) => {
        reportNonAbortError("market:list-aggregates", err, controller.signal);
        if (!controller.signal.aborted) setAggregates(new Map());
      });
    return () => controller.abort();
  }, [officialEnabled, sourcesLoaded, sourcesKey, installationRevision, aggregatesRevision]);

  useEffect(() => {
    if (!officialEnabled) return;
    const controller = new AbortController();
    API.listMarketSubmissions({ signal: controller.signal })
      .then(({ submissions: listed }) => {
        if (!controller.signal.aborted) setSubmissions(listed);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setSubmissionsFailed(true);
        reportNonAbortError("market:list-submissions", err, controller.signal);
      });
    return () => controller.abort();
  }, [officialEnabled]);

  const openEndpoint = (endpointKey: string) => navigate(endpointSettingsPath(endpointKey));

  const updateOfficial = async (patch: { enabled?: boolean; notice_seen?: boolean }) => {
    setOfficialBusy(true);
    try {
      const state = await API.updateOfficialService(patch);
      if (mounted.current) setOfficial(state);
    } catch (err) {
      if (mounted.current) pushToast(t("official_service_update_failed", { message: errMsg(err) }), "error");
    } finally {
      if (mounted.current) setOfficialBusy(false);
    }
  };

  const refreshAll = useCallback(async () => {
    const targets = new Set(sources.filter((source) => source.is_enabled).map((source) => source.id));
    setRefreshingAll(true);
    setRefreshingIds((current) => new Set([...current, ...targets]));
    try {
      const { sources: refreshed } = await API.refreshMarketSources();
      if (mounted.current) setSources((current) => mergeRefreshed(current, refreshed));
    } catch (err) {
      if (mounted.current) pushToast(t("market_action_failed", { message: errMsg(err) }), "error");
    } finally {
      if (mounted.current) {
        setRefreshingAll(false);
        setRefreshingIds((current) => new Set([...current].filter((id) => !targets.has(id))));
      }
    }
  }, [pushToast, sources, t]);

  const refreshOne = useCallback(
    async (id: number) => {
      setRefreshingIds((current) => new Set(current).add(id));
      try {
        const refreshed = await API.refreshMarketSource(id);
        if (mounted.current) setSources((current) => mergeRefreshed(current, [refreshed]));
      } catch (err) {
        if (mounted.current) pushToast(t("market_action_failed", { message: errMsg(err) }), "error");
      } finally {
        if (mounted.current) {
          setRefreshingIds((current) => {
            const next = new Set(current);
            next.delete(id);
            return next;
          });
        }
      }
    },
    [pushToast, t],
  );

  const sourcesById = useMemo(() => new Map(sources.map((source) => [source.id, source])), [sources]);
  const shownAggregates = officialEnabled ? aggregates : NO_AGGREGATES;
  const shownSubmissions = officialEnabled ? submissions : null;
  const skillEntry = selected?.type === "skill"
    ? entries?.find((item) => item.source_id === selected.source_id && item.slug === selected.slug && item.type === "skill")
    : null;
  const destination = (disabled = false) => hasSkills && (
    <AgentChoice inline label={t("market_skill_destination")} value={project ?? ""} disabled={disabled}
      items={[
        { value: "", label: t("skills_scope_global") },
        ...projects.map((item) => ({ value: item.name, label: item.title || item.name })),
      ]}
      onChange={(value) => setProject(value || undefined)} />
  );

  return (
    <div className="flex flex-col gap-6">
      <header className="space-y-1">
        <h2 className="text-xl font-semibold tracking-tight">{t("market_section_title")}</h2>
        <p className="text-sm text-muted-foreground">{t("market_section_desc")}</p>
      </header>

      {officialEnabled && official?.notice_seen === false && (
        <OfficialServiceNotice
          busy={officialBusy}
          onAcknowledge={() => void updateOfficial({ notice_seen: true })}
          onTurnOff={() => void updateOfficial({ enabled: false, notice_seen: true })}
        />
      )}

      <Tabs value={tab} onValueChange={(next: MarketTab) => navigate(marketSettingsPath(next), { replace: true })}>
        <div className="overflow-x-auto p-1">
          <TabsList>
            <TabsTrigger value="browse">{t("market_tab_browse")}</TabsTrigger>
            <TabsTrigger value="shared">
              {t("market_tab_shared")}
              {shownSubmissions && shownSubmissions.length > 0 && (
                <span className="text-muted-foreground tabular-nums">{shownSubmissions.length}</span>
              )}
            </TabsTrigger>
            <TabsTrigger value="settings">{t("market_tab_settings")}</TabsTrigger>
          </TabsList>
        </div>
        <TabsContent value="browse" className="mt-2">
          <MarketBrowseTab
            key={mediaParam ?? initialKind}
            initialKind={initialKind}
            officialEnabled={officialEnabled}
            initialMedia={mediaParam}
            sources={sources}
            entries={loadedProject === project ? entries : null}
            failed={entriesFailed}
            aggregates={shownAggregates}
            refreshingIds={refreshingIds}
            onOpen={setSelected}
            onOpenEndpoint={openEndpoint}
            onConfigureProxy={() => {
              focusProxyRef.current = true;
              navigate(marketSettingsPath("settings"), { replace: true });
            }}
          />
        </TabsContent>
        <TabsContent value="shared" className="mt-2">
          <MarketSharedTab
            officialEnabled={official?.enabled}
            submissions={shownSubmissions}
            failed={officialLoadError !== null || submissionsFailed}
          />
        </TabsContent>
        <TabsContent value="settings" keepMounted className="mt-2">
          <MarketSettingsTab
            active={tab === "settings"}
            focusProxyRef={focusProxyRef}
            sources={sources}
            onSourcesChange={setSources}
            refreshingIds={refreshingIds}
            refreshingAll={refreshingAll}
            onRefresh={(id) => void refreshOne(id)}
            onRefreshAll={() => void refreshAll()}
            official={official}
            officialLoadError={officialLoadError}
            onOfficialRetry={() => void loadOfficial()}
            officialBusy={officialBusy}
            onOfficialChange={setOfficial}
            onOfficialUpdate={(patch) => void updateOfficial(patch)}
          />
        </TabsContent>
      </Tabs>

      {skillEntry && (
        <MarketSkillDialog
          key={`${skillEntry.source_id}/${skillEntry.slug}/${skillEntry.version}`}
          entry={skillEntry}
          myRating={shownAggregates.get(aggregateKey(skillEntry.source_id, skillEntry.slug))?.my_rating}
          project={project}
          destination={destination}
          loaded={loadedProject === project}
          official={officialEnabled && sourcesById.get(skillEntry.source_id)?.kind === "official"}
          onRated={() => setAggregatesRevision((revision) => revision + 1)}
          onClose={() => setSelected(null)}
          onInstalled={() => {
            setInstallationRevision((revision) => revision + 1);
            setSelected(null);
          }}
        />
      )}
      {selected && selected.type === "endpoint" && (
        <MarketInstallDialog
          key={`${selected.source_id}/${selected.slug}`}
          entry={selected}
          official={
            officialEnabled && sourcesById.get(selected.source_id)?.kind === "official"
              ? {
                  aggregate: shownAggregates.get(aggregateKey(selected.source_id, selected.slug)) ?? null,
                  onRated: () => setAggregatesRevision((revision) => revision + 1),
                }
              : undefined
          }
          onClose={() => setSelected(null)}
          onInstallationChange={(installation) => {
            setInstallationRevision((revision) => revision + 1);
            setEntries(
              (current) =>
                current?.map((item) =>
                  item.source_id === selected.source_id && item.slug === selected.slug ? { ...item, installation } : item,
                ) ?? null,
            );
          }}
        />
      )}
    </div>
  );
}
