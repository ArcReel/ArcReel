import { useCallback, useEffect, useId, useRef, useState } from "react";
import { Check, ChevronRight, CircleAlert, Copy, Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";

import { API } from "@/api";
import { ApiRequestError } from "@/api/errors";
import { StudioErrorBanner } from "@/components/studio/shared/StudioErrorBanner";
import {
  AlertDialog,
  AlertDialogBody,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import type {
  ObjectStorageForceDisconnectResult,
  ObjectStorageRelocationMode,
  ObjectStorageRelocationPlan,
  ObjectStorageRelocationProgress,
  ObjectStorageRelocationRunResult,
  ObjectStorageRelocationTargetPayload,
  ObjectStorageSettings,
  ObjectStorageUnrecoverableItem,
} from "@/types";
import { errMsg, reportNonAbortError } from "@/utils/async";
import { copyText } from "@/utils/clipboard";

const holderKeys = new Map([
  ["project_version", "object_storage_holder_version"],
  ["deleted_project_version", "object_storage_holder_deleted_version"],
  ["project_media_locator", "object_storage_holder_media"],
  ["deleted_project_media_locator", "object_storage_holder_deleted_media"],
  ["global_asset", "object_storage_holder_asset"],
  ["global_view", "object_storage_holder_asset"],
  ["global_derivative", "object_storage_holder_derivative"],
  ["project_trash_version", "object_storage_holder_trash"],
  ["project_trash_snapshot", "object_storage_holder_trash"],
  ["project_trash_script_overwrite", "object_storage_holder_trash"],
  ["deleted_project_trash_version", "object_storage_holder_deleted_trash"],
  ["deleted_project_trash_snapshot", "object_storage_holder_deleted_trash"],
  ["deleted_project_trash_script_overwrite", "object_storage_holder_deleted_trash"],
]);

function formatBytes(bytes: number): string {
  if (bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return index === 0 ? `${Math.round(value)} ${units[index]}` : `${value.toFixed(1)} ${units[index]}`;
}

function RelocationProgress({ progress }: {
  progress: ObjectStorageRelocationProgress | ObjectStorageRelocationRunResult | null;
}) {
  const { t } = useTranslation("dashboard");
  if (!progress || progress.total_objects <= 0) return null;
  return (
    <p className="text-muted-foreground">
      {t("object_storage_relocation_progress", {
        completed: progress.completed_objects,
        total: progress.total_objects,
        downloaded: progress.downloaded_objects,
        reused: progress.reused_local_objects,
      })}
    </p>
  );
}

type RelocationOutcome =
  | { status: "ready" }
  | { status: "incomplete"; result: ObjectStorageRelocationRunResult }
  | { status: "run_error"; message: string };

type RelocationPhase =
  | { status: "loading"; outcome: RelocationOutcome }
  | { status: "plan_error"; error: unknown }
  | { status: "connection_changed" }
  | ({ plan: ObjectStorageRelocationPlan } & (
    | RelocationOutcome
    | { status: "running"; progress: ObjectStorageRelocationProgress | null }
    | { status: "cancelling" }
  ));

export function RelocationDialog({
  mode,
  target,
  initialConnectionId,
  initialDeleteRemote = true,
  onRun,
  onClose,
  onCompleted,
  onCancelled,
  onRequestForceDisconnect,
}: {
  mode: ObjectStorageRelocationMode;
  target?: ObjectStorageRelocationTargetPayload | null;
  initialConnectionId: number;
  initialDeleteRemote?: boolean;
  onRun: () => void;
  onClose: (refresh: boolean) => void;
  onCompleted: (result: ObjectStorageRelocationRunResult) => void;
  onCancelled: (settings: ObjectStorageSettings) => void;
  onRequestForceDisconnect: (items: ObjectStorageUnrecoverableItem[]) => void;
}) {
  const { t } = useTranslation(["dashboard", "common"]);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const keepRemoteId = useId();
  const [phase, setPhase] = useState<RelocationPhase>({ status: "loading", outcome: { status: "ready" } });
  const [keepRemote, setKeepRemote] = useState(!initialDeleteRemote);
  const refreshOnClose = useRef(false);
  const close = () => onClose(refreshOnClose.current);
  const loadPlan = () => setPhase({ status: "loading", outcome: { status: "ready" } });

  useEffect(() => {
    if (phase.status !== "loading") return;
    const controller = new AbortController();
    const { signal } = controller;
    void API.getObjectStorageRelocationPlan({ signal }).then((plan) => {
      if (signal.aborted) return;
      if (plan.connection_id !== initialConnectionId) {
        refreshOnClose.current = true;
        setPhase({ status: "connection_changed" });
        return;
      }
      if (plan.relocating) {
        refreshOnClose.current = true;
        if (plan.relocate_delete_remote !== null) setKeepRemote(!plan.relocate_delete_remote);
      }
      setPhase({ ...phase.outcome, plan });
    }).catch((error: unknown) => {
      if (!signal.aborted) setPhase({ status: "plan_error", error });
    });
    return () => controller.abort();
  }, [phase, initialConnectionId]);

  const running = phase.status === "running";
  useEffect(() => {
    if (!running) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const next = await API.getObjectStorageRelocationStatus({ signal: controller.signal });
        if (!controller.signal.aborted) {
          setPhase((current) => current.status === "running" ? { ...current, progress: next } : current);
        }
      } catch (err) {
        reportNonAbortError("object-storage:relocation-status", err, controller.signal);
      } finally {
        if (!controller.signal.aborted) {
          timer = setTimeout(() => void poll(), 300);
        }
      }
    };
    timer = setTimeout(() => void poll(), 300);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [running]);

  const busy = running || phase.status === "cancelling";
  const plan = "plan" in phase ? phase.plan : null;
  const incomplete = phase.status === "incomplete" ? phase.result : null;
  const reusableCount = plan?.reusable_local_object_count ?? 0;
  const inFlight = plan?.in_flight_uploads ?? 0;

  const canStart = !busy && plan !== null && inFlight === 0;
  const startOrRetry = async () => {
    if (!canStart) return;
    refreshOnClose.current = true;
    onRun();
    setPhase({ status: "running", plan, progress: null });
    try {
      const result = await API.runObjectStorageRelocation({
        mode,
        expected_connection_id: plan.connection_id,
        delete_remote_objects: !keepRemote,
        target: mode === "switch" ? (target ?? null) : null,
      });
      if (result.status === "completed") {
        onCompleted(result);
        return;
      }
      setPhase({ status: "loading", outcome: { status: "incomplete", result } });
    } catch (error) {
      setPhase({ status: "loading", outcome: { status: "run_error", message: errMsg(error) } });
    }
  };

  const handleCancelConvergence = async () => {
    if (busy || !plan?.relocating) return;
    setPhase({ status: "cancelling", plan });
    try {
      onCancelled(await API.cancelObjectStorageRelocation(plan.connection_id));
    } catch (error) {
      setPhase({ status: "run_error", plan, message: errMsg(error) });
    }
  };

  return (
    <AlertDialog
      open
      onOpenChange={(open) => {
        if (!open && !busy) close();
      }}
    >
      <AlertDialogContent size="lg" initialFocus={cancelRef}>
        <AlertDialogHeader>
          <AlertDialogTitle>
            {t(mode === "switch" ? "object_storage_relocation_title_switch" : "object_storage_relocation_title_delete")}
          </AlertDialogTitle>
        </AlertDialogHeader>
        <AlertDialogBody>
          <AlertDialogDescription>
            {t(mode === "switch" ? "object_storage_relocation_desc_switch" : "object_storage_relocation_desc_delete")}
          </AlertDialogDescription>
          <div className="flex flex-col gap-3">
            {phase.status === "loading" ? (
              <p className="flex items-center gap-2 text-sm text-muted-foreground">
                <Loader2 aria-hidden className="size-4 animate-spin text-primary" />
                {t("object_storage_relocation_loading_plan")}
              </p>
            ) : phase.status === "plan_error" ? (
              <StudioErrorBanner
                error={phase.error}
                action={{ label: t("common:retry"), onClick: loadPlan }}
              />
            ) : phase.status === "connection_changed" ? (
              <p role="alert" className="text-sm text-destructive">{t("object_storage_relocation_connection_changed")}</p>
            ) : (
              plan && (
                <>
                  <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1.5 rounded-md border border-border bg-muted/30 px-3 py-2.5 text-sm">
                    <dt className="text-muted-foreground">{t("object_storage_relocation_stat_in_use")}</dt>
                    <dd className="font-medium text-foreground">
                      {t("object_storage_relocation_stat_in_use_value", {
                        objects: plan.in_use_object_count,
                        references: plan.in_use_reference_count,
                      })}
                    </dd>
                    <dt className="text-muted-foreground">{t("object_storage_relocation_stat_download")}</dt>
                    <dd className="font-medium text-foreground">
                      {t("object_storage_relocation_stat_download_value", {
                        count: plan.download_object_count,
                        size: formatBytes(plan.estimated_download_bytes),
                      })}
                    </dd>
                    <dt className="text-muted-foreground">{t("object_storage_relocation_stat_reuse")}</dt>
                    <dd className="text-foreground">
                      {t("object_storage_relocation_stat_reuse_value", { count: reusableCount })}
                    </dd>
                  </dl>

                  {plan.pending_ingest_tasks > 0 && (
                    <div
                      role="status"
                      className="flex items-start gap-2 rounded-md border border-warn/40 bg-warn/10 px-3 py-2 text-xs text-warn"
                    >
                      <CircleAlert aria-hidden className="mt-0.5 size-3.5 shrink-0" />
                      <p className="min-w-0 flex-1 wrap-break-word">
                        {t("object_storage_pending_ingest", { count: plan.pending_ingest_tasks })}
                      </p>
                    </div>
                  )}

                  {inFlight > 0 && (
                    <div
                      role="alert"
                      className="flex items-start gap-2 rounded-md border border-warn/40 bg-warn/10 px-3 py-2 text-xs text-warn"
                    >
                      <CircleAlert aria-hidden className="mt-0.5 size-3.5 shrink-0" />
                      <p className="min-w-0 flex-1 wrap-break-word">
                        {t("object_storage_relocation_in_flight_warning", { count: inFlight })}
                      </p>
                      <Button size="xs" variant="outline" disabled={busy} onClick={loadPlan}>{t("common:refresh")}</Button>
                    </div>
                  )}

                  <div className="flex flex-col gap-1.5 rounded-md border border-border px-3 py-2.5">
                    <div className="flex items-start gap-2">
                      <Checkbox
                        id={keepRemoteId}
                        checked={keepRemote}
                        onCheckedChange={setKeepRemote}
                        disabled={busy || plan.relocating}
                      />
                      <label htmlFor={keepRemoteId} className="text-sm font-medium">
                        {t("object_storage_relocation_keep_remote_label")}
                      </label>
                    </div>
                    <p className="text-xs text-muted-foreground">
                      {t(
                        keepRemote
                          ? "object_storage_relocation_keep_remote_desc_checked"
                          : "object_storage_relocation_keep_remote_desc_unchecked",
                      )}
                    </p>
                  </div>
                </>
              )
            )}

            {running && (
              <div
                aria-live="polite"
                className="flex flex-col gap-1.5 rounded-md border border-primary/30 bg-primary/5 px-3 py-2.5 text-xs"
              >
                <p className="flex items-center gap-1.5 font-medium text-foreground">
                  <Loader2 aria-hidden className="size-3.5 animate-spin text-primary" />
                  {t("object_storage_relocation_running")}
                </p>
                <RelocationProgress progress={phase.progress} />
              </div>
            )}

            {incomplete && (
              <div
                role="alert"
                className="flex flex-col gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2.5 text-xs"
              >
                <p className="font-medium text-destructive">{t("object_storage_relocation_incomplete_title")}</p>
                {incomplete.error_message && (
                  <p className="wrap-break-word text-foreground">{incomplete.error_message}</p>
                )}
                <p className="text-muted-foreground">{t("object_storage_relocation_incomplete_desc")}</p>
                <RelocationProgress progress={incomplete} />
                {incomplete.conflicts_preserved > 0 && (
                  <p className="text-warn">
                    {t("object_storage_relocation_conflicts_note", { count: incomplete.conflicts_preserved })}
                  </p>
                )}
                {incomplete.error_detail && (
                  <Collapsible>
                    <CollapsibleTrigger render={<Button variant="ghost" size="xs" className="-ml-2" />}>
                      <ChevronRight aria-hidden className="transition-transform group-aria-expanded/button:rotate-90" />
                      {t("common:error_details")}
                    </CollapsibleTrigger>
                    <CollapsibleContent>
                      <p className="font-mono text-xs wrap-break-word text-muted-foreground" translate="no">
                        {incomplete.error_detail}
                      </p>
                    </CollapsibleContent>
                  </Collapsible>
                )}
              </div>
            )}

            {phase.status === "run_error" && (
              <p role="alert" className="text-sm wrap-break-word text-destructive">
                {phase.message}
              </p>
            )}
          </div>
        </AlertDialogBody>
        <AlertDialogFooter className="flex-wrap">
          {plan && (plan.relocating || incomplete?.unreachable) && (
            <Button
              variant="destructive"
              size="sm"
              className="mr-auto"
              disabled={busy}
              onClick={() => onRequestForceDisconnect(plan.unrecoverable_items)}
            >
              {t("object_storage_relocating_force_disconnect_entry")}
            </Button>
          )}
          {plan?.relocating && (
            <Button variant="outline" disabled={busy} onClick={() => void handleCancelConvergence()}>
              {phase.status === "cancelling" && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
              {t("object_storage_relocating_cancel")}
            </Button>
          )}
          <Button ref={cancelRef} variant="outline" disabled={busy} onClick={close}>
            {t(plan?.relocating ? "common:close" : "common:cancel")}
          </Button>
          <Button
            variant={mode === "delete" || !keepRemote ? "destructive" : "default"}
            disabled={!canStart}
            onClick={() => void startOrRetry()}
          >
            {running && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
            {incomplete
              ? t("object_storage_relocation_retry")
              : t(mode === "switch" ? "object_storage_relocation_start_switch" : "object_storage_relocation_start_delete")}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

export function ForceDisconnectDialog({
  initialItems,
  initialConnectionId,
  onClose,
  onDisconnected,
}: {
  initialConnectionId?: number | null;
  initialItems?: ObjectStorageUnrecoverableItem[] | null;
  onClose: () => void;
  onDisconnected: (result: ObjectStorageForceDisconnectResult) => void;
}) {
  const { t } = useTranslation(["dashboard", "common"]);
  const confirmedId = useRef(initialConnectionId ?? null);
  const [connectionId, setConnectionId] = useState(initialConnectionId ?? null);
  const [items, setItems] = useState<ObjectStorageUnrecoverableItem[]>(initialItems ?? []);
  const [loading, setLoading] = useState(initialItems == null || initialConnectionId == null);
  const [loadError, setLoadError] = useState<unknown>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copyError, setCopyError] = useState<unknown>(null);
  const copyTimer = useRef<number | undefined>(undefined);
  const [copied, setCopied] = useState(false);

  const loadController = useRef<AbortController | null>(null);
  const fetchItems = useCallback(async () => {
    loadController.current?.abort();
    const controller = new AbortController();
    loadController.current = controller;
    setLoading(true);
    setLoadError(null);
    try {
      const plan = await API.getObjectStorageRelocationPlan({ signal: controller.signal });
      if (controller.signal.aborted) return;
      if (confirmedId.current !== null && confirmedId.current !== plan.connection_id) {
        setConnectionId(null);
        setLoadError(new Error(t("object_storage_relocation_connection_changed")));
        return;
      }
      confirmedId.current = plan.connection_id;
      setConnectionId(plan.connection_id);
      setItems(plan.unrecoverable_items);
    } catch (err) {
      if (controller.signal.aborted) return;
      setLoadError(err);
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    // oxlint-disable-next-line react/set-state-in-effect -- 未传清单时于弹层打开拉取无法拉回列表，属于受控的初始化加载
    if (initialItems == null || initialConnectionId == null) void fetchItems();
    return () => loadController.current?.abort();
  }, [initialItems, initialConnectionId, fetchItems]);

  useEffect(() => {
    if (!copied) return;
    copyTimer.current = window.setTimeout(() => setCopied(false), 2000);
    return () => window.clearTimeout(copyTimer.current);
  }, [copied]);

  const holderLabel = (kind: string) => {
    const key = holderKeys.get(kind);
    return key ? t(key) : kind;
  };

  const handleCopy = async () => {
    const text = items.map((item) => `${holderLabel(item.holder_kind)}\t${item.holder_label}\t${item.path}\t${item.digest}`).join("\n");
    try {
      await copyText(text);
      setCopyError(null);
      setCopied(true);
    } catch (err) {
      setCopied(false);
      setCopyError(err);
    }
  };

  const handleConfirm = async () => {
    if (submitting || loading || connectionId === null || loadError !== null) return;
    setSubmitting(true);
    setError(null);
    try {
      const result = await API.forceDisconnectObjectStorage(connectionId, items.map((item) => item.confirmation_key));
      onDisconnected(result);
    } catch (err) {
      setError(errMsg(err));
      if (err instanceof ApiRequestError && err.status === 409) await fetchItems();
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AlertDialog
      open
      onOpenChange={(open) => {
        if (!open && !submitting) onClose();
      }}
    >
      <AlertDialogContent size="lg">
        <AlertDialogHeader>
          <AlertDialogTitle>{t("object_storage_force_disconnect_title")}</AlertDialogTitle>
        </AlertDialogHeader>
        <AlertDialogBody>
          <div className="flex flex-col gap-3">
            <AlertDialogDescription>{t("object_storage_force_disconnect_desc")}</AlertDialogDescription>

            {loading ? (
              <p className="flex items-center gap-2 text-xs text-muted-foreground">
                <Loader2 aria-hidden className="size-3.5 animate-spin text-primary" />
                {t("object_storage_relocation_loading_plan")}
              </p>
            ) : loadError !== null ? (
              <StudioErrorBanner
                error={loadError}
                action={{ label: t("common:retry"), onClick: () => void fetchItems() }}
              />
            ) : items.length === 0 ? (
              <p className="rounded-md border border-border bg-muted/30 px-3 py-2 text-xs text-foreground">
                {t("object_storage_force_disconnect_all_salvageable")}
              </p>
            ) : (
              <div className="flex flex-col gap-2 rounded-md border border-destructive/40 bg-destructive/10 p-3">
                <div className="flex items-center justify-between gap-2">
                  <p className="text-xs font-medium text-destructive">
                    {t("object_storage_force_disconnect_missing_title", { count: items.length })}
                  </p>
                  <Button variant="outline" size="xs" onClick={() => void handleCopy()}>
                    {copied ? <Check aria-hidden data-icon="inline-start" /> : <Copy aria-hidden data-icon="inline-start" />}
                    {t(copied ? "object_storage_force_disconnect_copied" : "object_storage_force_disconnect_copy")}
                  </Button>
                </div>
                {copyError !== null && <StudioErrorBanner error={copyError} className="text-xs" />}
                <ul className="relative flex flex-col gap-1.5 text-xs">
                  {items.map((item) => (
                    <li
                      key={item.confirmation_key}
                      className="flex flex-col gap-0.5 rounded border border-border/60 bg-background/80 px-2 py-1.5"
                    >
                      <span>{holderLabel(item.holder_kind)}</span>
                      <span className="font-medium wrap-break-word text-foreground">{item.holder_label}</span>
                      <span className="font-mono wrap-break-word text-muted-foreground" translate="no">
                        {item.path} · {item.digest.slice(0, 12)}
                      </span>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {error && (
              <p role="alert" className="text-sm wrap-break-word text-destructive">
                {error}
              </p>
            )}
          </div>
        </AlertDialogBody>
        <AlertDialogFooter>
          <AlertDialogCancel disabled={submitting}>{t("common:cancel")}</AlertDialogCancel>
          <Button variant="destructive" disabled={submitting || loading || connectionId === null || loadError !== null} onClick={() => void handleConfirm()}>
            {submitting && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
            {t("object_storage_force_disconnect_confirm")}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
