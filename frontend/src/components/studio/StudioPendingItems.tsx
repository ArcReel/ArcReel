import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { ArrowRight } from "lucide-react";
import { projectsApi } from "@/api/projects";
import { RequestErrorNotice } from "@/components/shared/RequestErrorNotice";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from "@/components/ui/popover";
import { useProjectsStore } from "@/stores/projects-store";
import type { PendingItem } from "@/types";
import { useStudio, useStudioProject } from "./studio-context";
import { STUDIO_STAGES } from "./studio-location";
import { useStudioScrollMemory, useStudioStore } from "./studio-store";

function PendingRow({ item, close }: { item: PendingItem; close?: () => void }) {
  const { t } = useTranslation("dashboard");
  const { openFocus } = useStudio();
  const { target } = item;
  const subject = target.kind === "asset" ? target.asset_id
    : "episode_id" in target ? t("studio_episode_number", { episode: target.episode_id }) : "";
  return (
    <button
      type="button"
      className="flex w-full items-center justify-between gap-3 rounded-lg p-2 text-left text-sm hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
      onClick={() => {
        close?.();
        openFocus(target, item.stage);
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

function CanvasItems({ items, scriptOnly }: { items: PendingItem[]; scriptOnly: boolean }) {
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
  if (!gaps.length) return null;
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

function PendingList(props: { close: () => void } | { scriptOnly: boolean }) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const project = useStudioProject();
  const scripts = useProjectsStore((s) => s.currentScripts);
  const [attempt, retry] = useState(0);
  const [items, setItems] = useState<PendingItem[] | { error: unknown } | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    projectsApi.getPendingItems(location.project, controller.signal).then(
      (data) => { if (!controller.signal.aborted) setItems(data.pending_items); },
      (error: unknown) => { if (!controller.signal.aborted) setItems({ error }); },
    );
    return () => controller.abort();
  }, [location.project, project, scripts, attempt]);

  if (!items) return "close" in props ? <p role="status">{t("common:loading")}</p> : null;
  if ("error" in items) return (
    <RequestErrorNotice
      error={items.error}
      summary={t("pending_error")}
      action={{ label: t("common:retry"), onClick: () => retry(attempt + 1) }}
    />
  );
  if ("scriptOnly" in props) return <CanvasItems items={items} scriptOnly={props.scriptOnly} />;
  const { close } = props;
  if (!items.length) return <p className="text-muted-foreground">{t("pending_empty")}</p>;
  return STUDIO_STAGES.map((stage) => {
    const group = items.filter((item) => item.stage === stage);
    return group.length ? (
      <section key={stage}>
        <h3 className="px-2 text-xs font-medium text-muted-foreground">{t(`studio_stage_${stage}`)} · {group.length}</h3>
        {group.map((item) => <PendingRow key={rowKey(item)} item={item} close={close} />)}
      </section>
    ) : null;
  });
}

export function StudioFailureCanvas({ scriptOnly = false }: { scriptOnly?: boolean }) {
  const { location } = useStudio();
  return <PendingList key={JSON.stringify([location.project, location.episode])} scriptOnly={scriptOnly} />;
}

export function StudioNextStep() {
  const { t } = useTranslation("dashboard");
  const [open, setOpen] = useState(false);
  const { location } = useStudio();
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger render={<Button size="sm" className="hover:bg-primary/90" />} data-testid="studio-next-step">
        {t("studio_next_step")}
        <ArrowRight aria-hidden data-icon="inline-end" />
      </PopoverTrigger>
      <PopoverContent align="end" className="glass-surface max-h-[min(70vh,var(--available-height))] w-88 max-w-[90vw]">
        <PopoverTitle className="mx-2">{t("pending_title")}</PopoverTitle>
        {open && <PendingList key={location.project} close={() => setOpen(false)} />}
      </PopoverContent>
    </Popover>
  );
}
