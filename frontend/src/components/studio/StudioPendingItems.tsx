import { episodePosition } from "@/utils/episode-display";
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { ChevronDown } from "lucide-react";
import { projectsApi } from "@/api/projects";
import { StudioErrorBanner } from "./shared/StudioErrorBanner";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from "@/components/ui/popover";
import { useProjectsStore } from "@/stores/projects-store";
import type { PendingItem } from "@/types";
import { useStudio, useStudioProject } from "./studio-context";
import { STUDIO_STAGES } from "./studio-location";
import { useStudioScrollMemory, useStudioStore } from "./studio-store";

function PendingRow({ item, close, onPrefetch }: { item: PendingItem; close?: () => void; onPrefetch?: (stage: PendingItem["stage"]) => void }) {
  const { t } = useTranslation("dashboard");
  const { openFocus } = useStudio();
  const { target } = item;
  const episodes = useStudioProject()?.episodes ?? [];
  const subject = target.kind === "asset" ? target.asset_id
    : "episode_id" in target ? t("studio_episode_number", { episode: episodePosition(episodes, target.episode_id) ?? target.episode_id }) : "";
  const preloadTarget = onPrefetch ? () => onPrefetch(item.stage) : undefined;
  return (
    <button
      type="button"
      className="flex w-full items-center justify-between gap-3 rounded-lg p-2 text-left text-sm hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
      onPointerEnter={preloadTarget}
      onFocus={preloadTarget}
      onClick={() => {
        close?.();
        openFocus(target, item.stage === "assets" ? undefined : item.stage);
      }}
    >
      <span className="min-w-0">
        <span className="block truncate font-medium">{subject} {item.shot_number}</span>
        <span className="text-xs text-muted-foreground">{t(`pending_${item.reason}`)}</span>
      </span>
      <span className="max-w-1/2 text-right font-medium text-primary">{t(`pending_${item.action}`)}</span>
    </button>
  );
}

function rowKey(item: PendingItem) {
  return JSON.stringify([item.target, item.reason, item.action]);
}

function CanvasItems({ items, scriptOnly, fallback }: { items: PendingItem[]; scriptOnly: boolean; fallback?: ReactNode }) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const key = `pending.gaps:${location.episode}`;
  const value = useStudioStore((s) => s.viewState[key]);
  const gaps = items.filter(({ target, stage, reason }) =>
    "episode_id" in target && target.episode_id === location.episode &&
    (stage === "script" || (!scriptOnly && (reason === "missing_video" || reason === "media_unavailable"))),
  );
  const hasShots = gaps.some((item) => item.shot_number);
  const filter = typeof value === "string" && hasShots ? value : "";
  const scroll = useStudioScrollMemory<HTMLDivElement>(key);
  if (!gaps.length) return fallback;
  const visible = gaps.filter((item) => !filter || item.shot_number?.toLowerCase().includes(filter.trim().toLowerCase()));
  return (
    <div className="flex min-h-0 flex-col gap-2" data-testid="studio-failure-canvas">
      {hasShots ? (
        <Input
          type="search"
          data-testid="studio-gap-filter"
          placeholder={t("pending_filter")}
          aria-label={t("pending_filter")}
          value={filter}
          onChange={(event) => useStudioStore.getState().setViewState(key, event.target.value)}
          className="shrink-0"
        />
      ) : null}
      <div className="relative min-h-0 overflow-y-auto" ref={scroll} data-testid="studio-gap-list">
        {visible.map((item) => <PendingRow key={rowKey(item)} item={item} />)}
        {!visible.length && <p className="text-sm text-muted-foreground">{t("pending_no_matches")}</p>}
      </div>
    </div>
  );
}

type Items = PendingItem[] | { error: unknown } | null;
const PendingContext = createContext<{ items: Items; retry: () => void }>({ items: null, retry: () => {} });

export function StudioPendingProvider({ children }: { children: ReactNode }) {
  const { location } = useStudio();
  const project = useStudioProject();
  const scripts = useProjectsStore((s) => s.currentScripts);
  const [attempt, retry] = useState(0);
  const [items, setItems] = useState<Items>(null);
  useEffect(() => {
    if (!project) return;
    const controller = new AbortController();
    projectsApi.getPendingItems(location.project, controller.signal).then(
      (data) => { if (!controller.signal.aborted) setItems(data.pending_items); },
      (error: unknown) => { if (!controller.signal.aborted) setItems({ error }); },
    );
    return () => controller.abort();
  }, [location.project, project, scripts, attempt]);

  return <PendingContext.Provider value={{ items, retry: () => retry(attempt + 1) }}>{children}</PendingContext.Provider>;
}

function PendingList(props: { close: () => void; onPrefetch?: (stage: PendingItem["stage"]) => void } | { scriptOnly: boolean; fallback?: ReactNode }) {
  const { t } = useTranslation("dashboard");
  const { items, retry } = useContext(PendingContext);

  if (!items) return "close" in props ? <p role="status">{t("common:loading")}</p> : props.fallback;
  if ("error" in items) return (
    <StudioErrorBanner
      error={items.error}
      summary={t("pending_error")}
      action={{ label: t("common:retry"), onClick: retry }}
    />
  );
  if ("scriptOnly" in props) return <CanvasItems items={items} {...props} />;
  const { close, onPrefetch } = props;
  if (!items.length) return <p className="text-muted-foreground">{t("pending_empty")}</p>;
  return (["assets", ...STUDIO_STAGES] as const).map((stage) => {
    const group = items.filter((item) => item.stage === stage);
    return group.length ? (
      <section key={stage}>
        <h3 className="mb-1 rounded-lg bg-(--sg-idle-soft) px-2 py-1 text-xs font-semibold text-muted-foreground">{t(`studio_stage_${stage}`)} · {group.length}</h3>
        {group.map((item) => <PendingRow key={rowKey(item)} item={item} close={close} onPrefetch={onPrefetch} />)}
      </section>
    ) : null;
  });
}

export function StudioFailureCanvas({ scriptOnly = false, fallback }: { scriptOnly?: boolean; fallback?: ReactNode }) {
  const { location } = useStudio();
  return <PendingList key={JSON.stringify([location.project, location.episode])} scriptOnly={scriptOnly} fallback={fallback} />;
}

export function StudioNextStep({ onPrefetch }: { onPrefetch?: (stage: PendingItem["stage"]) => void }) {
  const { t } = useTranslation("dashboard");
  const [open, setOpen] = useState(false);
  const { location } = useStudio();
  const { items } = useContext(PendingContext);
  const ready = Array.isArray(items);
  const pendingCount = ready ? items.length : 0;
  const next = ready ? items.find((item) => item.stage === (location.view === "workbench" ? location.stage : location.view)) ?? items[0] : null;
  const countLabel = pendingCount > 0 ? t("studio_pending_count", { n: pendingCount }) : null;
  const accessibleName = countLabel ? `${countLabel} · ${t("studio_next_step")}` : t("studio_next_step");
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        data-testid="studio-next-step"
        aria-label={accessibleName}
        title={next ? t(`pending_${next.action}`) : undefined}
        className="group/next sg-press inline-flex max-md:max-w-[32vw] max-md:gap-1 max-md:px-2 h-[34px] shrink-0 items-center gap-2 rounded-full border border-border/80 bg-(image:--sg-btn-glass) px-3 text-[0.82rem] font-medium leading-none text-foreground shadow-[inset_0_1px_0_var(--sg-btn-rim),var(--sg-btn-shadow)] transition-[background-image,border-color,transform] duration-150 outline-none hover:bg-(image:--sg-btn-glass-hover) focus-visible:ring-2 focus-visible:ring-ring aria-expanded:bg-(image:--sg-btn-glass-hover)"
      >
        <span className="inline-flex items-center font-semibold leading-none max-md:block max-md:truncate">{t("studio_next_step")}</span>
        {countLabel && (
          <>
            <span aria-hidden className="h-3 w-px shrink-0 bg-border" />
            <span className="inline-flex items-center gap-1.5 text-xs font-medium leading-none text-warn tabular-nums">
              <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-warn" />
              <span className="sg-pending-label leading-none">{countLabel}</span>
              <span className="sg-pending-short leading-none">{pendingCount}</span>
            </span>
          </>
        )}
        <ChevronDown
          aria-hidden
          className="size-3.5 shrink-0 text-muted-foreground transition-transform duration-150 group-aria-expanded/next:rotate-180"
        />
      </PopoverTrigger>
      <PopoverContent align="end" className="glass-surface max-h-[min(70vh,var(--available-height))] w-96 max-w-[90vw] overflow-hidden rounded-2xl p-3">
        <PopoverTitle className="mx-2 text-base font-semibold">{t("pending_title")}</PopoverTitle>
        <div className="relative min-h-0 space-y-2 overflow-y-auto">
          <PendingList close={() => setOpen(false)} onPrefetch={onPrefetch} />
        </div>
        {next && <p className="border-t px-2 pt-2 text-xs text-muted-foreground">{t("studio_pending_cost")}</p>}
      </PopoverContent>
    </Popover>
  );
}
