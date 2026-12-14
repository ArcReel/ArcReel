import { useState, type CSSProperties } from "react";
import { Link } from "wouter";
import { ChevronRight, Clapperboard, Download, Loader2, MoreHorizontal, Pencil, RotateCw, Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { API, ApiRequestError } from "@/api";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { API_BASE } from "@/api/transport";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { useAppStore } from "@/stores/app-store";
import type { RefreshProjectResult } from "@/stores/projects-store";
import { errMsg } from "@/utils/async";
import { formatRelativeTime, isJustNow } from "@/utils/date-format";
import { getProjectDisplayName } from "@/utils/projects/project-display";
import type { ProjectStatus, ProjectSummary } from "@/types";
import { asProjectStatus, completedRatio, projectState, type ProjectState } from "./lobby-projects";

export type ProjectOperation = "retry" | "rename" | "delete";

export interface ProjectCardActions {
  onRename: (project: ProjectSummary) => void;
  onExport: (project: ProjectSummary) => void;
  onDelete: (project: ProjectSummary) => void;
  onStartRetry: (name: string) => boolean;
  onFinish: (name: string) => void;
  onRepaired: () => Promise<RefreshProjectResult>;
}

type ProjectCardProps = {
  project: ProjectSummary;
  /** 进入项目的地址，缺省为旧工作台。 */
  href?: string;
  displayName?: string;
  operation?: ProjectOperation;
  refreshEpoch?: number;
  exporting?: boolean;
} & (
  | { readOnly: true; actions?: never }
  | { readOnly?: false; actions: ProjectCardActions }
);

const STATE_DOT: Record<ProjectState, string> = {
  repair: "bg-warn",
  not_started: "bg-muted-foreground",
  in_progress: "bg-primary",
  source_remaining: "bg-primary",
  completed: "bg-good",
};

const STATE_LABEL: Record<ProjectState, string> = {
  repair: "dashboard:lobby_card_needs_repair",
  not_started: "dashboard:lobby_card_status_empty",
  in_progress: "dashboard:lobby_card_status_in_progress",
  source_remaining: "dashboard:lobby_card_status_in_progress",
  completed: "dashboard:lobby_card_status_completed",
};

export function ProjectCard({ project, href, displayName, readOnly, actions, operation, refreshEpoch = 0, exporting }: ProjectCardProps) {
  const { t, i18n } = useTranslation(["dashboard", "onboarding"]);
  const status = asProjectStatus(project.status);
  const state = projectState(status);
  const title = displayName ?? getProjectDisplayName(project.title, t("dashboard:untitled_project"));
  const hasEpisodes = (status?.episodes_summary.total ?? 0) > 0;

  return (
    <article
      className="group relative flex min-w-0 flex-1 flex-col overflow-hidden rounded-xl border border-border bg-card transition-colors duration-fast hover:border-primary/40 has-focus-visible:border-ring"
    >
      <Link
        href={href ?? `/app/projects/${project.name}`}
        className="flex flex-1 flex-col text-foreground no-underline outline-none"
      >
        <Poster thumbnail={project.thumbnail} refreshEpoch={refreshEpoch} />
        <div className="flex min-w-0 flex-1 flex-col gap-2 px-3.5 pt-3 pb-3.5">
          <h3 className="min-w-0 text-base font-medium">
            <TruncatedText text={title} focusable={false} />
          </h3>
          <span className="inline-flex items-center gap-1.5 text-xs text-subtle-foreground">
            <span aria-hidden className={cn("size-1.5 rounded-full", STATE_DOT[state])} />
            {t(STATE_LABEL[state])}
          </span>
          {state !== "repair" && hasEpisodes && (
            <div aria-hidden className="h-1 overflow-hidden rounded-full bg-muted">
              <div
                className={cn("h-full w-(--progress) rounded-full", state === "completed" ? "bg-good" : "bg-primary")}
                style={{ "--progress": `${completedRatio(status) * 100}%` } as CSSProperties}
              />
            </div>
          )}
          <p className="mt-auto text-xs text-muted-foreground">
            {[episodesText(status, state, t), updatedText(project.last_activity_at, i18n.language, t)]
              .filter(Boolean)
              .join(" · ")}
          </p>
          {readOnly && <span className="sr-only">{t("onboarding:demo_badge")}</span>}
        </div>
      </Link>

      {state === "repair" && (
        <RepairPanel
          project={project}
          reason={status?.repair_reason ?? null}
          actions={actions}
          running={operation === "retry"}
          disabled={!!operation || !!exporting}
        />
      )}

      {actions && (
        <div className="absolute top-2 right-2 transition-opacity duration-fast pointer-fine:opacity-0 pointer-fine:group-hover:opacity-100 pointer-fine:group-has-focus-visible:opacity-100 pointer-fine:has-aria-expanded:opacity-100">
          <DropdownMenu>
            <DropdownMenuTrigger
              disabled={!!operation}
              render={
                <Button variant="secondary" size="icon-sm" aria-label={t("dashboard:lobby_card_actions", { title })} />
              }
            >
              <MoreHorizontal aria-hidden />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem disabled={!!operation} onClick={() => actions.onRename(project)}>
                <Pencil aria-hidden />
                {t("dashboard:lobby_card_rename")}
              </DropdownMenuItem>
              <DropdownMenuItem disabled={!!operation} onClick={() => actions.onExport(project)}>
                <Download aria-hidden />
                {t("dashboard:lobby_card_export")}
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem variant="destructive" disabled={!!operation} onClick={() => actions.onDelete(project)}>
                <Trash2 aria-hidden />
                {t("dashboard:lobby_card_delete")}
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      )}
    </article>
  );
}

function RepairPanel({
  project,
  reason,
  actions,
  running,
  disabled,
}: {
  project: ProjectSummary;
  reason: string | null;
  actions?: ProjectCardActions;
  running: boolean;
  disabled: boolean;
}) {
  const { t } = useTranslation("dashboard");
  const [previousReason, setPreviousReason] = useState(reason);
  const [detail, setDetail] = useState(reason);
  if (reason !== previousReason) {
    setPreviousReason(reason);
    setDetail(reason);
  }

  const retry = async () => {
    if (!actions?.onStartRetry(project.name)) return;
    try {
      await API.retryProjectMigration(project.name);
      const refreshed = await actions.onRepaired();
      if (refreshed === "success") {
        useAppStore.getState().pushToast(t("migration_retry_succeeded"), "success");
      }
    } catch (err) {
      const diagnostic = err instanceof ApiRequestError ? err.diagnostic : null;
      if (diagnostic && typeof diagnostic === "object" && "reason" in diagnostic && typeof diagnostic.reason === "string") {
        setDetail(diagnostic.reason);
      }
      useAppStore.getState().pushToast(t("lobby_card_repair_retry_failed", { message: errMsg(err) }), "error");
      await actions.onRepaired();
    } finally {
      actions.onFinish(project.name);
    }
  };

  return (
    <div className="flex flex-col gap-2 border-t border-border px-3.5 pt-2.5 pb-3">
      <p className="text-xs text-subtle-foreground">{t("lobby_card_repair_reason")}</p>
      <Collapsible className="flex flex-col gap-1.5">
        <div className="flex flex-wrap items-center gap-1.5">
          {actions && (
            <Button variant="outline" size="xs" disabled={disabled} onClick={() => void retry()}>
              {running ? (
                <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />
              ) : (
                <RotateCw aria-hidden data-icon="inline-start" />
              )}
              {running ? t("migration_retry_running") : t("lobby_card_repair_retry")}
            </Button>
          )}
          {detail && (
            <CollapsibleTrigger render={<Button variant="ghost" size="xs" />}>
              <ChevronRight aria-hidden data-icon="inline-start" className="group-aria-expanded/button:rotate-90" />
              {t("lobby_card_repair_details")}
            </CollapsibleTrigger>
          )}
        </div>
        {detail && (
          <CollapsibleContent>
            <p className="font-mono text-xs break-words text-muted-foreground">{detail}</p>
          </CollapsibleContent>
        )}
      </Collapsible>
    </div>
  );
}

const FILES_URL_PREFIX = `${API_BASE}/files/`;

function posterSrc(url: string): string {
  if (!url.startsWith(FILES_URL_PREFIX)) return url;
  return `${url}${url.includes("?") ? "&" : "?"}w=640`;
}

function Poster({ thumbnail, refreshEpoch }: { thumbnail: string | null | undefined; refreshEpoch: number }) {
  const [failedKey, setFailedKey] = useState<string | null>(null);
  const src = thumbnail ? posterSrc(thumbnail) : null;
  const coverKey = `${refreshEpoch}:${src}`;
  return (
    <div className="relative grid aspect-2/1 place-items-center overflow-hidden bg-linear-to-br from-primary/15 via-muted to-background">
      {src && failedKey !== coverKey ? (
        <img
          key={src}
          src={src}
          alt=""
          loading="lazy"
          decoding="async"
          className="absolute inset-0 size-full object-cover"
          onError={() => setFailedKey(coverKey)}
        />
      ) : (
        <Clapperboard aria-hidden className="size-6 text-muted-foreground/60" />
      )}
    </div>
  );
}

type Translate = ReturnType<typeof useTranslation>["t"];

function episodesText(status: ProjectStatus | null, state: ProjectState, t: Translate): string | null {
  const episodes = status?.episodes_summary;
  if (!episodes || episodes.total === 0) return null;
  if (state === "in_progress") {
    return t("dashboard:lobby_card_progress", { completed: episodes.completed, total: episodes.total });
  }
  if (state === "source_remaining") return t("dashboard:lobby_card_source_remaining", { count: episodes.total });
  return t("dashboard:lobby_card_episode_count", { count: episodes.total });
}

function updatedText(lastActivityAt: string | null | undefined, lang: string, t: Translate): string | null {
  if (isJustNow(lastActivityAt)) return t("dashboard:lobby_card_updated_just_now");
  const time = formatRelativeTime(lastActivityAt, lang);
  return time ? t("dashboard:lobby_card_updated", { time }) : null;
}
