import { memo, useRef, useState, type ReactNode } from "react";
import { Link } from "wouter";
import { preloadWorkbench } from "@/workbench-chunk";
import { ChevronRight, Copy, Download, Loader2, MoreHorizontal, Pencil, RotateCw, Trash2 } from "lucide-react";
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
import { useAppStore } from "@/stores/app-store";
import type { RefreshProjectResult } from "@/stores/projects-store";
import { errMsg } from "@/utils/async";
import { formatRelativeTime, isJustNow } from "@/utils/date-format";
import { getProjectDisplayName } from "@/utils/projects/project-display";
import type { LobbyPipeline, ProjectSummary } from "@/types";

export type ProjectOperation = "retry" | "rename" | "duplicate" | "delete";

export interface ProjectCardActions {
  onDuplicate: (project: ProjectSummary) => Promise<void>;
  onRename: (project: ProjectSummary) => void;
  onExport: (project: ProjectSummary) => void;
  onDelete: (project: ProjectSummary) => void;
  onStartRetry: (name: string) => boolean;
  onFinish: (name: string) => void;
  onRepaired: () => Promise<RefreshProjectResult>;
}

export type LobbyProjectCardProps = {
  project: ProjectSummary;
  href: string;
  displayName?: string;
  operation?: ProjectOperation;
  refreshEpoch?: number;
  exporting?: boolean;
  actions: ProjectCardActions;
};

function Pipeline({ progress }: { progress: LobbyPipeline }) {
  const { t } = useTranslation("dashboard");
  const { shots, assets, storyboards, videos, edit } = progress;
  const ratio = (ready: number, total: number) => total ? `${ready}/${total}` : "—";
  const stages = [
    ["script", 0, 0, String(shots)],
    ["assets", assets.ready, assets.total, ratio(assets.ready, assets.total)],
    ["shots", videos.ready, videos.total, ratio(videos.ready, videos.total)],
    ["edit", edit.video_clips, edit.clips, ratio(edit.video_clips, edit.clips)],
  ] as const;
  return (
    <div className="grid grid-cols-4 gap-2 text-xs tabular-nums">
      {stages.map(([stage, ready, total, count]) => {
        const hint = stage === "shots" && storyboards.total
          ? t("pipeline_storyboards", { ready: storyboards.ready, total: storyboards.total })
          : t(`pipeline_${stage}`);
        return (
          <div key={stage} className="min-w-0 space-y-1.5" title={hint}>
            <div className="h-1 overflow-hidden rounded-full bg-foreground/10">
              {stage === "script" ? (
                shots > 0 && <div className="size-1 rounded-full bg-primary" />
              ) : (
                <div className="h-full rounded-full bg-primary" style={{ width: `${total ? 100 * ready / total : 0}%` }} />
              )}
            </div>
            <div className="truncate text-muted-foreground">{t(`studio_stage_${stage}`)}</div>
            <span className="block truncate font-medium" aria-label={`${hint} ${count}`}>{count}</span>
          </div>
        );
      })}
    </div>
  );
}

export const LobbyProjectCard = memo(function LobbyProjectCard({ project, href, displayName, actions, operation, refreshEpoch = 0, exporting, resume }:
  LobbyProjectCardProps & { resume?: ReactNode }) {
  const { t, i18n } = useTranslation("dashboard");
  const status = project.status;
  const progress = status.pipeline;
  const title = getProjectDisplayName(project.title, t("untitled_project"));
  const updated = updatedText(project.last_activity_at, i18n.language, t);
  const mode = project.content_mode;
  const metadata = [
    mode && t(({ narration: "narration_visuals", drama: "drama_animation", ad: "ad_short_video" })[mode]),
    project.generation_mode && t(`route_${project.generation_mode}`),
    project.aspect_ratio,
  ].filter(Boolean).join(" · ");
  const menuLabel = t("dashboard:lobby_card_actions", { title: displayName ?? title });

  return (
    <article className="surface-island group relative flex min-w-0 flex-1 flex-col overflow-hidden transition-shadow hover:ring-1 hover:ring-primary/40 has-focus-visible:ring-2 has-focus-visible:ring-ring">
      <Link href={href} onPointerEnter={preloadWorkbench} onFocus={preloadWorkbench}
        className={cn("flex flex-1 flex-col text-foreground no-underline outline-none", resume && "grid grid-cols-1 md:grid-cols-[minmax(0,1.05fr)_minmax(0,1fr)]")}>
        <Poster thumbnail={project.thumbnail} refreshEpoch={refreshEpoch} name={project.name} hero={Boolean(resume)} />
        <div className={cn("flex min-w-0 flex-1 flex-col gap-3 p-4", resume && "justify-evenly gap-4 sm:px-8 sm:py-6")}>
          <div className={cn("space-y-1", resume && "sm:pr-7")}>
            <h2 className={cn("min-w-0 font-semibold tracking-tight", resume ? "text-3xl" : "text-base")}>
              <span className="block truncate" title={title}>{title}</span>
            </h2>
            {/* 网格卡为同名项目的标识和元数据各留一行，避免其中一张换行时整排跳动。 */}
            <div className={cn("flex min-w-0 flex-wrap items-center gap-1.5 text-xs text-muted-foreground",
              !resume && "min-h-[calc(2lh+0.625rem)] content-start")}>
              {displayName && displayName !== title && (
                <span className="max-w-full truncate rounded bg-muted px-1.5 py-0.5" title={project.name}>{project.name}</span>
              )}
              {metadata && <span className="truncate">{metadata}</span>}
            </div>
          </div>
          {progress && <Pipeline progress={progress} />}
          <div className={cn("flex flex-wrap items-end justify-between gap-3", !resume && "mt-auto")}>
            <div className="min-w-0 space-y-1">
              <p className="flex items-center gap-1.5 text-sm font-medium">
                <ChevronRight className="size-4 shrink-0 text-primary" aria-hidden />
                {progress ? t(`pipeline_next_${progress.next_step.kind}`, { n: progress.next_step.count }) : t("lobby_card_needs_repair")}
              </p>
              {updated && <p className="text-xs text-muted-foreground">{updated}</p>}
            </div>
            {resume}
          </div>
        </div>
      </Link>
      {status.needs_repair && (
        <RepairPanel project={project} reason={status.repair_reason} actions={actions}
          running={operation === "retry"} disabled={!!operation || !!exporting} />
      )}

      <div className={cn("absolute top-2 right-2 transition-opacity duration-150",
        !operation && "[@media(hover:hover)_and_(pointer:fine)]:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 has-aria-expanded:opacity-100")}>
        <CardActionsMenu project={project} label={menuLabel} actions={actions} operation={operation} exporting={exporting} />
      </div>
    </article>
  );
});

function CardActionsMenu({
  project,
  label,
  actions,
  operation,
  exporting,
}: {
  project: ProjectSummary;
  label: string;
  actions: ProjectCardActions;
  operation?: ProjectOperation;
  exporting?: boolean;
}) {
  const { t } = useTranslation("dashboard");
  const [mounted, setMounted] = useState(false);
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const icon = operation === "duplicate"
    ? <Loader2 className="animate-spin" aria-hidden />
    : <MoreHorizontal aria-hidden />;

  if (!mounted) {
    return (
      <Button
        variant="secondary"
        size="icon-sm"
        disabled={!!operation}
        aria-label={label}
        onClick={() => {
          setMounted(true);
          setOpen(true);
        }}
        onKeyDown={(event) => {
          if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            setMounted(true);
            setOpen(true);
          }
        }}
      >
        {icon}
      </Button>
    );
  }

  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <DropdownMenuTrigger
        disabled={!!operation}
        render={<Button ref={triggerRef} variant="secondary" size="icon-sm" aria-label={label} />}
      >
        {icon}
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="end"
        finalFocus={(closeType) => (closeType === "keyboard" ? triggerRef.current : true)}
      >
        <DropdownMenuItem disabled={!!operation} onClick={() => actions.onRename(project)}>
          <Pencil aria-hidden />
          {t("dashboard:lobby_card_rename")}
        </DropdownMenuItem>
        <DropdownMenuItem disabled={!!operation} onClick={() => void actions.onDuplicate(project)}>
          <Copy aria-hidden />
          {t("lobby_duplicate")}
        </DropdownMenuItem>
        <DropdownMenuItem disabled={!!operation || exporting} onClick={() => actions.onExport(project)}>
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
  actions: ProjectCardActions;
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
    if (!actions.onStartRetry(project.name)) return;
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
          <Button variant="outline" size="xs" disabled={disabled} onClick={() => void retry()}>
            {running ? (
              <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />
            ) : (
              <RotateCw aria-hidden data-icon="inline-start" />
            )}
            {running ? t("migration_retry_running") : t("lobby_card_repair_retry")}
          </Button>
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

function posterSrc(url: string, width: number): string {
  return `${url}${url.includes("?") ? "&" : "?"}w=${width}`;
}

function Poster({ thumbnail, refreshEpoch, name, hero }: { thumbnail: string | null; refreshEpoch: number; name: string; hero: boolean }) {
  const [failedKey, setFailedKey] = useState<string | null>(null);
  const local = thumbnail?.startsWith(FILES_URL_PREFIX) ? thumbnail : null;
  const src = local ? posterSrc(local, 640) : thumbnail;
  const sizes = hero
    ? "auto, (min-width: 48rem) 51vw, 100vw"
    : "auto, (min-width: 64rem) 24vw, (min-width: 40rem) 46vw, 100vw";
  const coverKey = `${refreshEpoch}:${src}`;
  return (
    <div className="relative grid aspect-video w-full place-items-center overflow-hidden bg-linear-to-br from-primary/20 via-muted to-primary/5">
      {src && failedKey !== coverKey ? (
        <img
          key={src}
          src={src}
          srcSet={local ? `${src} 640w, ${posterSrc(local, 1280)} 1280w` : undefined}
          sizes={local ? sizes : undefined}
          alt=""
          loading="lazy"
          decoding="async"
          className="absolute inset-0 size-full object-cover"
          onError={() => setFailedKey(coverKey)}
        />
      ) : (
        <PlaceholderPoster name={name} />
      )}
    </div>
  );
}

/** 为尚未生成画面的项目绘制固定色调的片头，不用外部图片或额外请求。 */
function PlaceholderPoster({ name }: { name: string }) {
  const seed = Array.from(name).reduce((hash, char) => (hash * 31 + char.charCodeAt(0)) >>> 0, 0);
  const hue = (seed * 137) % 360;
  const sun = 110 + (seed * 71) % 180;
  const ridge = 85 + (seed * 53) % 230;
  return <svg aria-hidden viewBox="0 0 400 200" preserveAspectRatio="xMidYMid slice" className="absolute inset-0 size-full"
    style={{ background: `linear-gradient(165deg, hsl(${hue} 32% 28%), hsl(${hue + 30} 43% 70%) 50%, #f8d4ac 74%)` }}>
    <circle cx={sun} cy="89" r="42" fill="#fff4d8" opacity=".88" />
    <circle cx={sun} cy="89" r="48" stroke="#fff4d8" fill="none" opacity=".45" />
    <path d={`M0 127 Q72 98 ${ridge} 109 T400 88 V200 H0Z`} fill={`hsl(${hue} 28% 46%)`} opacity=".65" />
    <path d={`M0 90 Q${ridge} 162 400 116 V200 H0Z`} fill={`hsl(${hue} 32% 33%)`} />
    <path d={`M0 177 Q${ridge} 102 400 155 V200 H0Z`} fill={`hsl(${hue} 34% 21%)`} />
    <path d={`M0 143 Q${ridge} 203 400 169 V200 H0Z`} fill={`hsl(${hue} 38% 15%)`} />
  </svg>;
}

type Translate = ReturnType<typeof useTranslation>["t"];

function updatedText(lastActivityAt: string | null | undefined, lang: string, t: Translate): string | null {
  if (isJustNow(lastActivityAt)) return t("dashboard:lobby_card_updated_just_now");
  const time = formatRelativeTime(lastActivityAt, lang);
  return time ? t("dashboard:lobby_card_updated", { time }) : null;
}
