import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { ArrowRight, CircleCheck, Loader2, RefreshCcw, RotateCcw } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link, useLocation } from "wouter";
import { API, ApiRequestError } from "@/api";
import { settingsSectionPath } from "@/app-routes";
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
import { useAuthStore } from "@/stores/auth-store";
import type { RefreshProjectResult } from "@/stores/projects-store";
import type { DeletedProject, DeletedProjectListing } from "@/types";
import { errMsg } from "@/utils/async";
import { formatShortDateTime } from "@/utils/date-format";
import { formatFileSize } from "@/utils/file-size";
import { getProjectDisplayName } from "@/utils/projects/project-display";
import { createListRefresh, invalidateProjectList, retryProjectList } from "@/components/studio/lobby/model/list-refresh";

type ListingState = { status: "loading" } | { status: "error"; message: string } | { status: "ready"; listing: DeletedProjectListing };

interface Restored {
  id: string;
  title: string;
  /** 恢复后的目录名；原名被占用时服务端加了后缀。 */
  name: string;
  renamed: boolean;
  receipt: number;
}

// 按删除记录而非项目名互斥，跨面板重挂载。只向完成时仍可见的面板交付结果。
type Operation = "restore" | "purge";
const pending = new Map<string, Operation>();
const deletedList = createListRefresh();
let latestReceipt = 0;
useAuthStore.subscribe((state, previous) => {
  if (state.sessionVersion !== previous.sessionVersion) pending.clear();
});

const panels = new Set<{
  setBusyIds: (ids: ReadonlyMap<string, Operation>) => void;
  setFailure: (id: string, message: string) => void;
  dropProject: (id: string) => void;
  restored: (item: Restored) => void;
  refreshed: (through: number) => void;
}>();

function setBusy(id: string, operation: Operation | null) {
  if (operation) pending.set(id, operation);
  else pending.delete(id);
  for (const panel of panels) panel.setBusyIds(new Map(pending));
}

async function refreshLists() {
  // 只放行发起读取时已确认的恢复。后到的回执仍要等自己的回读。
  const through = latestReceipt;
  const results = await Promise.all([deletedList.refresh(), invalidateProjectList()]);
  if (results.some((result) => result !== undefined && result !== "success")) return false;
  for (const panel of panels) panel.refreshed(through);
  return true;
}

function useDeletedProjectsAction() {
  const { t } = useTranslation("dashboard");
  const [, navigate] = useLocation();
  return {
    label: t("lobby_deleted_projects"),
    onClick: () => navigate(`~${settingsSectionPath("general", { focus: "deleted-projects" })}`),
  };
}

interface DeletedProjectsPanelProps {
  /** 恢复后打开项目的地址（按恢复后的名字）。 */
  openHref: (name: string) => string;
}

/**
 * 已删除项目：整体恢复只新增项目，原名被占用时服务端改用新名字，不覆盖现有项目（ADR 0024）。
 * 恢复结果留在列表上方，可直接打开恢复出的项目。
 */
export function DeletedProjectsPanel({ openHref }: DeletedProjectsPanelProps) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [, navigate] = useLocation();
  const [state, setState] = useState<ListingState>({ status: "loading" });
  const [refreshing, setRefreshing] = useState(false);
  const [busyIds, setBusyIds] = useState<ReadonlyMap<string, Operation>>(() => new Map(pending));
  const [restored, setRestored] = useState<Restored[]>([]);
  const [refreshedThrough, setRefreshedThrough] = useState(0);
  const [failures, setFailures] = useState(() => new Map<string, string>());
  const returnAction = useDeletedProjectsAction();
  const [purging, setPurging] = useState<DeletedProject | null>(null);
  const controllerRef = useRef<AbortController | null>(null);

  const load = useCallback(async (): Promise<RefreshProjectResult> => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const { signal } = controller;
    try {
      const listing = await API.listDeletedProjects({ signal });
      if (signal.aborted) return "cancelled";
      setBusyIds(new Map(pending));
      setState({ status: "ready", listing });
      return "success";
    } catch (error) {
      if (signal.aborted) return "cancelled";
      setState({ status: "error", message: errMsg(error) });
      return "failed";
    }
  }, []);

  const waiting = restored.filter((item) => item.receipt > refreshedThrough);
  async function retry() {
    setRefreshing(true);
    if (waiting.length) await refreshLists();
    else await deletedList.refresh();
    setRefreshing(false);
  }

  function clearFailure(id: string) {
    setFailures((current) => {
      const next = new Map(current);
      next.delete(id);
      return next;
    });
  }

  const titleOf = (project: DeletedProject) => getProjectDisplayName(project.title, project.name);

  const restoredText = (item: Restored) => item.renamed
    ? t("dashboard:deleted_projects_restored_renamed", { title: item.title, name: item.name })
    : t("dashboard:deleted_projects_restored", { title: item.title });

  useLayoutEffect(() => {
    const unsubscribe = deletedList.subscribe(load);
    void deletedList.refresh();
    const controllers = controllerRef;
    const panel = {
      setBusyIds,
      setFailure(id: string, message: string) {
        setFailures((current) => new Map(current).set(id, message));
      },
      dropProject(id: string) {
        setState((current) => current.status === "ready"
          ? { status: "ready", listing: { ...current.listing, projects: current.listing.projects.filter((p) => p.id !== id) } }
          : current);
      },
      refreshed(through: number) {
        setRefreshedThrough((current) => Math.max(current, through));
      },
      restored(item: Restored) {
        setRestored((current) => [item, ...current.filter((other) => other.id !== item.id)]);
      },
    };
    panels.add(panel);
    return () => {
      panels.delete(panel);
      unsubscribe();
      controllers.current?.abort();
    };
  }, [load]);

  // 写请求不随视图取消。只有服务端回执能给出新目录名，列表里少了一行不能证明恢复成功。
  const restore = async (project: DeletedProject) => {
    const { id } = project;
    if (pending.has(id)) return;
    const { sessionVersion } = useAuthStore.getState();
    setBusy(id, "restore");
    clearFailure(id);
    const title = titleOf(project);
    try {
      const { name } = await API.restoreDeletedProject(id);
      if (!name) throw new Error("Missing restored project name");
      if (sessionVersion !== useAuthStore.getState().sessionVersion) return;
      for (const panel of panels) panel.dropProject(id);
      const item = { id, title, name, renamed: name !== project.name, receipt: ++latestReceipt };
      const needsRefresh = !(await refreshLists());
      if (sessionVersion !== useAuthStore.getState().sessionVersion) return;
      if (panels.size) {
        for (const panel of panels) panel.restored(item);
      } else {
        useAppStore.getState().pushNotification(
          needsRefresh ? t("dashboard:project_list_refresh_failed", { name }) : restoredText(item),
          needsRefresh ? "warning" : "success",
          {
            scope: "global",
            action: needsRefresh ? {
              label: t("dashboard:settings_back_lobby"),
              onClick: () => retryProjectList(navigate),
            } : {
              label: t("dashboard:deleted_projects_open", { name }),
              onClick: () => navigate(`~${openHref(name)}`),
            },
          },
        );
      }
    } catch (error) {
      if (sessionVersion !== useAuthStore.getState().sessionVersion) return;
      const rejected = (error instanceof ApiRequestError && error.status !== undefined);
      const message = rejected
        ? t("dashboard:deleted_projects_restore_failed", { title, message: errMsg(error) })
        : t("dashboard:deleted_projects_restore_unknown", { title });
      if (!rejected) await refreshLists();
      if (sessionVersion !== useAuthStore.getState().sessionVersion) return;
      if (!panels.size) {
        useAppStore.getState().pushNotification(message, rejected ? "error" : "warning", {
          scope: "global", action: returnAction,
        });
      }
      for (const panel of panels) panel.setFailure(id, message);
    } finally {
      if (sessionVersion === useAuthStore.getState().sessionVersion) setBusy(id, null);
    }
  };

  let body;
  if (state.status === "loading" || (state.status === "ready" && !state.listing.projects.length)) {
    // 单行项目的两行文字（5 + 4）和上下内边距（3 × 2）随根字号同步缩放。
    body = <p className="flex min-h-15 items-center px-4 py-3 text-sm text-muted-foreground">
      {t(state.status === "loading" ? "dashboard:deleted_projects_loading" : "dashboard:deleted_projects_empty")}
    </p>;
  } else if (state.status === "error") {
    body = (
      <p role={waiting.length ? undefined : "alert"} className="px-4 py-3 text-sm wrap-break-word text-destructive">
        {t("dashboard:deleted_projects_load_failed", { message: state.message })}
      </p>
    );
  } else {
    body = (
      <ul className="flex flex-col divide-y divide-border">
        {state.listing.projects.map((project) => {
          const operation = busyIds.get(project.id);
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
                  disabled={Boolean(operation)}
                  aria-label={t("dashboard:deleted_projects_restore_label", { title })}
                  onClick={() => void restore(project)}
                >
                  {operation === "restore" ? (
                    <Loader2 data-icon="inline-start" aria-hidden className="animate-spin" />
                  ) : (
                    <RotateCcw data-icon="inline-start" aria-hidden />
                  )}
                  {t("dashboard:deleted_projects_restore_action")}
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={Boolean(operation)}
                  aria-label={t("dashboard:deleted_projects_purge_label", { title })}
                  onClick={() => {
                    clearFailure(project.id);
                    setPurging(project);
                  }}
                >
                  {operation === "purge" && <Loader2 data-icon="inline-start" aria-hidden className="animate-spin" />}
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
          onClick={() => void retry()}
        >
          <RefreshCcw data-icon="inline-start" aria-hidden className={refreshing ? "animate-spin" : undefined} />
          {t("dashboard:deleted_projects_refresh")}
        </Button>
      </div>
      {waiting.map(({ id, name }) => (
        <p key={id} role="alert" className="text-sm wrap-break-word text-warn">
          {t("dashboard:project_list_refresh_failed", { name })}
        </p>
      ))}
      {(state.status === "error" || waiting.length > 0) && (
        <Button className="self-start" variant="outline" size="sm" disabled={refreshing} onClick={() => void retry()}>
          {t("dashboard:file_view_retry")}
        </Button>
      )}
      {restored.length > waiting.length && (
        <ul aria-label={t("dashboard:deleted_projects_restored_list")} className="flex flex-col gap-2">
          {restored.filter((item) => item.receipt <= refreshedThrough).map((item) => (
            <li key={item.id} role="status" className="flex flex-wrap items-center gap-x-3 gap-y-2 surface-raised ring-1 ring-border/60 px-4 py-3">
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
      {Array.from(failures, ([id, message]) => (
        <p key={id} role="alert" className="text-sm wrap-break-word text-destructive">{message}</p>
      ))}
      <div className="surface-raised ring-1 ring-border/60">{body}</div>
      <PurgeDeletedProjectDialog
        project={purging}
        title={purging ? titleOf(purging) : ""}
        blocked={purging !== null && busyIds.has(purging.id)}
        onClose={() => setPurging(null)}
      />
    </div>
  );
}

function PurgeDeletedProjectDialog({
  project,
  title,
  blocked,
  onClose,
}: {
  project: DeletedProject | null;
  title: string;
  blocked: boolean;
  onClose: () => void;
}) {
  const { t } = useTranslation(["dashboard", "common"]);
  const returnAction = useDeletedProjectsAction();
  const visible = useRef(false);
  useLayoutEffect(() => {
    visible.current = true;
    return () => { visible.current = false; };
  }, []);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [shown, setShown] = useState({ project, title });
  if (project !== shown.project) {
    setShown({ project, title: project ? title : shown.title });
    setError(null);
  }

  const confirm = async () => {
    if (!shown.project || running || blocked || pending.has(shown.project.id)) return;
    const { id } = shown.project;
    const { sessionVersion } = useAuthStore.getState();
    setBusy(id, "purge");
    setRunning(true);
    setError(null);
    try {
      await API.purgeDeletedProject(id);
      if (sessionVersion !== useAuthStore.getState().sessionVersion) return;
      if (!panels.size) {
        useAppStore.getState().pushNotification(t("dashboard:deleted_projects_purged", { title: shown.title }), "success", {
          scope: "global", action: returnAction,
        });
      }
      for (const panel of panels) panel.dropProject(id);
      void deletedList.refresh();
      onClose();
    } catch (err) {
      if (sessionVersion !== useAuthStore.getState().sessionVersion) return;
      const message = t("dashboard:deleted_projects_purge_failed", { title: shown.title, message: errMsg(err) });
      if (visible.current) setError(message);
      else if (panels.size) {
        for (const panel of panels) panel.setFailure(id, message);
      } else {
        useAppStore.getState().pushNotification(message, "error", { scope: "global", action: returnAction });
      }
    } finally {
      if (sessionVersion === useAuthStore.getState().sessionVersion) setBusy(id, null);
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
