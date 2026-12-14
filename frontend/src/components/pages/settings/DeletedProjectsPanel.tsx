import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowRight, CircleCheck, Loader2, RefreshCcw, RotateCcw } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link, useLocation } from "wouter";
import { API } from "@/api";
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
import { useAppStore } from "@/stores/app-store";
import type { DeletedProject, DeletedProjectListing } from "@/types";
import { errMsg } from "@/utils/async";
import { formatShortDateTime } from "@/utils/date-format";
import { formatFileSize } from "@/utils/file-size";
import { getProjectDisplayName } from "@/utils/projects/project-display";

type ListingState = { status: "loading" } | { status: "error"; message: string } | { status: "ready"; listing: DeletedProjectListing };

interface Restored {
  id: string;
  title: string;
  /** 恢复后的目录名；原名被占用时服务端加了后缀。 */
  name: string;
  renamed: boolean;
}

// 恢复请求可跨越面板的卸载与重挂载。只保留在途 ID，结果交给完成时仍在显示的面板。
const restoringIds = new Set<string>();
const panels = new Set<{
  setBusyIds: (ids: ReadonlySet<string>) => void;
  setFailure: (message: string) => void;
  restored: (item: Restored) => void;
}>();

function setBusy(id: string, busy: boolean) {
  if (busy) restoringIds.add(id);
  else restoringIds.delete(id);
  for (const panel of panels) panel.setBusyIds(new Set(restoringIds));
}

interface DeletedProjectsPanelProps {
  /** 恢复后打开项目的地址（按恢复后的名字）。 */
  openHref: (name: string) => string;
  /** 恢复成功后通知调用方刷新自己的项目列表。 */
  onRestored?: () => unknown;
}

/**
 * 已删除项目：整体恢复只新增项目，原名被占用时服务端改用新名字，不覆盖现有项目（ADR 0024）。
 * 恢复结果留在列表上方，可直接打开恢复出的项目。
 */
export function DeletedProjectsPanel({ openHref, onRestored }: DeletedProjectsPanelProps) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [, navigate] = useLocation();
  const [state, setState] = useState<ListingState>({ status: "loading" });
  const [refreshing, setRefreshing] = useState(false);
  const [busyIds, setBusyIds] = useState<ReadonlySet<string>>(new Set());
  const [restored, setRestored] = useState<Restored[]>([]);
  const [failure, setFailure] = useState<string | null>(null);
  const [purging, setPurging] = useState<DeletedProject | null>(null);
  const controllerRef = useRef<AbortController | null>(null);

  const load = useCallback(() => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const { signal } = controller;
    API.listDeletedProjects({ signal })
      .then((listing) => {
        if (signal.aborted) return;
        setBusyIds(new Set(restoringIds));
        setState({ status: "ready", listing });
      })
      .catch((error: unknown) => {
        if (!signal.aborted) setState({ status: "error", message: errMsg(error) });
      })
      .finally(() => {
        if (!signal.aborted) setRefreshing(false);
      });
  }, []);

  useEffect(() => {
    load();
    const controllers = controllerRef;
    return () => {
      controllers.current?.abort();
    };
  }, [load]);

  const titleOf = (project: DeletedProject) => getProjectDisplayName(project.title, project.name);

  const restoredText = (item: Restored) => item.renamed
    ? t("dashboard:deleted_projects_restored_renamed", { title: item.title, name: item.name })
    : t("dashboard:deleted_projects_restored", { title: item.title });

  const dropProject = useCallback((id: string) => {
    setState((current) =>
      current.status === "ready"
        ? { status: "ready", listing: { ...current.listing, projects: current.listing.projects.filter((p) => p.id !== id) } }
        : current,
    );
    load();
  }, [load]);

  useEffect(() => {
    const panel = {
      setBusyIds,
      setFailure,
      restored(item: Restored) {
        setRestored((current) => [item, ...current.filter((other) => other.id !== item.id)]);
        dropProject(item.id);
        onRestored?.();
      },
    };
    panels.add(panel);
    return () => {
      panels.delete(panel);
    };
  }, [dropProject, onRestored]);

  // 恢复写入项目数据，不挂页面卸载的取消信号（前端规范：计费或写请求不随视图取消）。
  const restore = async (project: DeletedProject) => {
    if (restoringIds.has(project.id)) return;
    setBusy(project.id, true);
    setFailure(null);
    try {
      const { name } = await API.restoreDeletedProject(project.id);
      const restoredProject = { id: project.id, title: titleOf(project), name, renamed: name !== project.name };
      if (panels.size === 0) {
        useAppStore.getState().pushNotification(restoredText(restoredProject), "success", {
          action: { label: t("dashboard:deleted_projects_open", { name }), onClick: () => navigate(`~${openHref(name)}`) },
        });
        return;
      }
      for (const panel of panels) panel.restored(restoredProject);
    } catch (error) {
      const message = t("dashboard:deleted_projects_restore_failed", { title: titleOf(project), message: errMsg(error) });
      if (panels.size === 0) useAppStore.getState().pushNotification(message, "error");
      for (const panel of panels) panel.setFailure(message);
    } finally {
      setBusy(project.id, false);
    }
  };

  let body;
  if (state.status === "loading") {
    body = <p className="px-4 py-3 text-sm text-muted-foreground">{t("dashboard:deleted_projects_loading")}</p>;
  } else if (state.status === "error") {
    body = (
      <div className="flex flex-col items-start gap-2 px-4 py-3 text-sm text-destructive">
        <p className="wrap-break-word">{t("dashboard:deleted_projects_load_failed", { message: state.message })}</p>
        <Button variant="outline" size="sm" onClick={() => load()}>
          {t("dashboard:file_view_retry")}
        </Button>
      </div>
    );
  } else if (state.listing.projects.length === 0) {
    body = <p className="px-4 py-3 text-sm text-muted-foreground">{t("dashboard:deleted_projects_empty")}</p>;
  } else {
    body = (
      <ul className="flex flex-col divide-y divide-border">
        {state.listing.projects.map((project) => {
          const busy = busyIds.has(project.id);
          const title = titleOf(project);
          return (
            <li key={project.id} className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-3">
              <div className="flex min-w-0 flex-1 basis-60 flex-col">
                <TruncatedText text={title} className="text-sm font-medium" />
                <span className="text-xs text-muted-foreground">
                  {t("dashboard:deleted_projects_meta", {
                    time: formatShortDateTime(project.deleted_at) ?? project.deleted_at,
                    expires: formatShortDateTime(project.expires_at) ?? project.expires_at,
                    size: formatFileSize(project.size),
                  })}
                </span>
              </div>
              <div className="flex shrink-0 items-center gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  aria-label={t("dashboard:deleted_projects_restore_label", { title })}
                  onClick={() => void restore(project)}
                >
                  {busy ? (
                    <Loader2 data-icon="inline-start" aria-hidden className="animate-spin" />
                  ) : (
                    <RotateCcw data-icon="inline-start" aria-hidden />
                  )}
                  {t("dashboard:deleted_projects_restore_action")}
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={busy}
                  aria-label={t("dashboard:deleted_projects_purge_label", { title })}
                  onClick={() => setPurging(project)}
                >
                  {t("dashboard:deleted_projects_purge_action")}
                </Button>
              </div>
            </li>
          );
        })}
      </ul>
    );
  }

  const retentionDays = state.status === "ready" ? state.listing.retention_days : 30;
  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-start justify-between gap-3">
        <p className="text-sm text-muted-foreground">{t("dashboard:deleted_projects_description", { days: retentionDays })}</p>
        <Button
          variant="ghost"
          size="sm"
          disabled={refreshing}
          onClick={() => {
            setRefreshing(true);
            load();
          }}
        >
          <RefreshCcw data-icon="inline-start" aria-hidden className={refreshing ? "animate-spin" : undefined} />
          {t("dashboard:deleted_projects_refresh")}
        </Button>
      </div>
      {restored.length > 0 && (
        <ul aria-label={t("dashboard:deleted_projects_restored_list")} className="flex flex-col gap-2">
          {restored.map((item) => (
            <li key={item.id} role="status" className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border border-border bg-card px-4 py-3">
              <CircleCheck aria-hidden className="size-4 shrink-0 text-primary" />
              <p className="min-w-0 flex-1 basis-60 text-sm wrap-break-word">
                {restoredText(item)}
              </p>
              <Link href={`~${openHref(item.name)}`} className={buttonVariants({ variant: "outline", size: "sm" })}>
                {t("dashboard:deleted_projects_open", { name: item.name })}
                <ArrowRight data-icon="inline-end" aria-hidden />
              </Link>
            </li>
          ))}
        </ul>
      )}
      {failure && (
        <p role="alert" className="text-sm wrap-break-word text-destructive">
          {failure}
        </p>
      )}
      <div className="rounded-lg border border-border bg-card">{body}</div>
      <PurgeDeletedProjectDialog
        project={purging}
        title={purging ? titleOf(purging) : ""}
        blocked={purging !== null && busyIds.has(purging.id)}
        onClose={() => setPurging(null)}
        onPurged={dropProject}
      />
    </div>
  );
}

function PurgeDeletedProjectDialog({
  project,
  title,
  blocked,
  onClose,
  onPurged,
}: {
  project: DeletedProject | null;
  title: string;
  blocked: boolean;
  onClose: () => void;
  onPurged: (id: string) => void;
}) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [shown, setShown] = useState({ project, title });
  if (project !== null && project !== shown.project) {
    setShown({ project, title });
    setError(null);
  }

  const confirm = async () => {
    if (!shown.project || running || blocked || restoringIds.has(shown.project.id)) return;
    setRunning(true);
    setError(null);
    try {
      await API.purgeDeletedProject(shown.project.id);
      onPurged(shown.project.id);
      onClose();
    } catch (err) {
      setError(t("dashboard:trash_action_failed", { message: errMsg(err) }));
    } finally {
      setRunning(false);
    }
  };

  return (
    <AlertDialog
      open={project !== null}
      onOpenChange={(next) => {
        if (!next && !running) onClose();
      }}
    >
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{t("dashboard:deleted_projects_purge_title", { title: shown.title })}</AlertDialogTitle>
        </AlertDialogHeader>
        <AlertDialogBody>
          <div className="flex flex-col gap-3">
            <AlertDialogDescription>{t("dashboard:deleted_projects_purge_description")}</AlertDialogDescription>
            {error && (
              <p role="alert" className="text-sm text-destructive">
                {error}
              </p>
            )}
          </div>
        </AlertDialogBody>
        <AlertDialogFooter>
          <AlertDialogCancel disabled={running}>{t("common:cancel")}</AlertDialogCancel>
          <AlertDialogAction
            variant="destructive"
            disabled={running || blocked}
            onClick={(event) => {
              event.preventDefault();
              void confirm();
            }}
          >
            {running && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
            {t("dashboard:deleted_projects_purge_confirm")}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
