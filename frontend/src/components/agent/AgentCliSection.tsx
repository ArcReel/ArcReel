import { useCallback, useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  Download,
  FolderCog,
  Loader2,
  RefreshCw,
  RotateCw,
  Terminal,
  XCircle,
} from "lucide-react";
import { useTranslation } from "react-i18next";

import { API } from "@/api";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import { useAppStore } from "@/stores/app-store";
import type { CliEngineStatus, CliInstallChannel, CliJobStatus, CliResolutionSource } from "@/types";
import { errMsg } from "@/utils/async";

function sourceBadgeKey(source: CliResolutionSource): string {
  switch (source) {
    case "explicit":
      return "agent_cli_source_explicit";
    case "managed":
      return "agent_cli_source_managed";
    case "path":
      return "agent_cli_source_path";
    default:
      return "agent_cli_source_none";
  }
}

function channelBadgeKey(channel: CliInstallChannel): string {
  switch (channel) {
    case "managed":
      return "agent_cli_channel_managed";
    case "native_updater":
      return "agent_cli_channel_native";
    case "homebrew":
      return "agent_cli_channel_homebrew";
    case "npm":
      return "agent_cli_channel_npm";
    case "pnpm":
      return "agent_cli_channel_pnpm";
    case "bun":
      return "agent_cli_channel_bun";
    default:
      return "agent_cli_channel_manual";
  }
}

export function AgentCliSection() {
  const { t } = useTranslation(["dashboard", "common"]);
  const [engines, setEngines] = useState<CliEngineStatus[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busyEngine, setBusyEngine] = useState<string | null>(null);
  const [pathTarget, setPathTarget] = useState<CliEngineStatus | null>(null);
  const [pathDraft, setPathDraft] = useState("");
  const [savingPath, setSavingPath] = useState(false);

  const loadController = useRef<AbortController | null>(null);
  const pollTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const loadStatuses = useCallback(async (showSpinner = false) => {
    loadController.current?.abort();
    const controller = new AbortController();
    loadController.current = controller;
    if (showSpinner) setLoading(true);
    setLoadError(null);
    try {
      const res = await API.listAgentCliStatuses({ signal: controller.signal });
      if (controller.signal.aborted) return;
      setEngines(res.engines ?? []);
    } catch (err) {
      if (controller.signal.aborted) return;
      setLoadError(errMsg(err));
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- mount 时异步拉取智能体引擎 CLI 状态
    void loadStatuses(true);
    return () => {
      loadController.current?.abort();
      if (pollTimer.current) clearTimeout(pollTimer.current);
    };
  }, [loadStatuses]);

  const pollJob = useCallback(
    (initialJob: CliJobStatus) => {
      if (pollTimer.current) clearTimeout(pollTimer.current);
      if (initialJob.status !== "queued" && initialJob.status !== "running") return;

      const scheduleNext = (jobId: string) => {
        pollTimer.current = setTimeout(() => {
          void (async () => {
            try {
              const latest = await API.getAgentCliJob(jobId);
              setEngines((prev) =>
                prev.map((engine) =>
                  engine.engine_kind === latest.engine_kind ? { ...engine, active_job: latest } : engine,
                ),
              );
              if (latest.status === "queued" || latest.status === "running") {
                scheduleNext(latest.job_id);
              } else {
                if (latest.status === "completed") {
                  useAppStore
                    .getState()
                    .pushToast(t("dashboard:agent_cli_job_completed", { name: latest.engine_kind }), "success");
                } else if (latest.error) {
                  useAppStore.getState().pushToast(latest.error, "error");
                }
                await loadStatuses(false);
              }
            } catch {
              await loadStatuses(false);
            }
          })();
        }, 800);
      };

      scheduleNext(initialJob.job_id);
    },
    [loadStatuses, t],
  );

  const handleInstall = useCallback(
    async (engine: CliEngineStatus) => {
      setBusyEngine(engine.engine_kind);
      try {
        const job = await API.installAgentCli(engine.engine_kind);
        setEngines((prev) =>
          prev.map((item) => (item.engine_kind === engine.engine_kind ? { ...item, active_job: job } : item)),
        );
        pollJob(job);
      } catch (err) {
        useAppStore.getState().pushToast(errMsg(err), "error");
      } finally {
        setBusyEngine(null);
      }
    },
    [pollJob],
  );

  const handleUpdate = useCallback(
    async (engine: CliEngineStatus) => {
      setBusyEngine(engine.engine_kind);
      try {
        const job = await API.updateAgentCli(engine.engine_kind);
        setEngines((prev) =>
          prev.map((item) => (item.engine_kind === engine.engine_kind ? { ...item, active_job: job } : item)),
        );
        pollJob(job);
      } catch (err) {
        useAppStore.getState().pushToast(errMsg(err), "error");
      } finally {
        setBusyEngine(null);
      }
    },
    [pollJob],
  );

  const openPathDialog = (engine: CliEngineStatus) => {
    setPathTarget(engine);
    setPathDraft(engine.explicit_path ?? "");
  };

  const handleSavePath = async () => {
    if (!pathTarget) return;
    setSavingPath(true);
    try {
      const updated = await API.setAgentCliPath(pathTarget.engine_kind, pathDraft.trim() || null);
      setEngines((prev) => prev.map((item) => (item.engine_kind === updated.engine_kind ? updated : item)));
      setPathTarget(null);
      useAppStore.getState().pushToast(t("dashboard:agent_cli_path_saved"), "success");
    } catch (err) {
      useAppStore.getState().pushToast(errMsg(err), "error");
    } finally {
      setSavingPath(false);
    }
  };

  return (
    <section aria-labelledby="agent-cli-section-title" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <h3 id="agent-cli-section-title" className="text-base font-medium">
            {t("dashboard:agent_cli_section_title")}
          </h3>
          <p className="text-sm text-muted-foreground">{t("dashboard:agent_cli_section_desc")}</p>
        </div>
        <Button variant="outline" size="sm" className="shrink-0" onClick={() => void loadStatuses(true)} disabled={loading}>
          <RefreshCw aria-hidden data-icon="inline-start" className={loading ? "animate-spin" : undefined} />
          {t("dashboard:agent_cli_refresh")}
        </Button>
      </div>

      {loadError && (
        <div className="flex flex-col items-start gap-2 rounded-lg border border-destructive/40 bg-destructive/5 p-3">
          <p role="alert" className="text-sm text-destructive">
            {t("dashboard:load_failed", { message: loadError })}
          </p>
          <Button variant="outline" size="sm" onClick={() => void loadStatuses(true)}>
            <RotateCw aria-hidden data-icon="inline-start" />
            {t("common:retry")}
          </Button>
        </div>
      )}

      {loading && engines.length === 0 ? (
        <div className="flex items-center gap-2 rounded-lg border border-border p-4 text-sm text-muted-foreground">
          <Loader2 aria-hidden className="size-4 animate-spin" />
          {t("common:loading")}
        </div>
      ) : (
        <div className="flex flex-col gap-3">
          {engines.map((engine) => {
            const job = engine.active_job;
            const jobActive = job?.status === "queued" || job?.status === "running";
            const actionBusy = busyEngine === engine.engine_kind || jobActive;
            const canControlledUpdate =
              engine.installed &&
              (engine.update_policy === "managed_verified" || engine.update_policy === "controlled_channel");

            return (
              <div
                key={engine.engine_kind}
                className="flex flex-col gap-3 rounded-lg border border-border bg-card p-4"
              >
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="flex min-w-0 flex-1 flex-col gap-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <Terminal aria-hidden className="size-4 text-muted-foreground" />
                      <span className="font-medium">{engine.display_name}</span>
                      {engine.installed ? (
                        <Badge variant="secondary">
                          <CheckCircle2 aria-hidden />
                          {t("dashboard:agent_cli_installed")}
                        </Badge>
                      ) : (
                        <Badge variant="outline">
                          <XCircle aria-hidden />
                          {t("dashboard:agent_cli_not_installed")}
                        </Badge>
                      )}
                      {engine.installed && (
                        <Badge variant="outline">{t(`dashboard:${sourceBadgeKey(engine.resolved_source)}`)}</Badge>
                      )}
                      {engine.installed && engine.install_channel !== "none" && (
                        <Badge variant="outline">{t(`dashboard:${channelBadgeKey(engine.install_channel)}`)}</Badge>
                      )}
                      {engine.active_lease_count > 0 && (
                        <Badge variant="outline">
                          {t("dashboard:agent_cli_active_leases", { count: engine.active_lease_count })}
                        </Badge>
                      )}
                    </div>

                    {engine.version && (
                      <p className="text-xs text-muted-foreground">
                        {t("dashboard:agent_cli_version_label", { version: engine.version })}
                      </p>
                    )}

                    {engine.resolved_path ? (
                      <div className="flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground">
                        <span className="shrink-0">{t("dashboard:agent_cli_path_label")}</span>
                        <TruncatedText text={engine.resolved_path} className="min-w-0" />
                      </div>
                    ) : (
                      <p className="text-xs text-muted-foreground wrap-break-word">{engine.manual_install_hint}</p>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <Button variant="outline" size="sm" onClick={() => openPathDialog(engine)} disabled={actionBusy}>
                      <FolderCog aria-hidden data-icon="inline-start" />
                      {t("dashboard:agent_cli_configure_path")}
                    </Button>
                    {engine.supports_managed_distribution && engine.resolved_source !== "managed" && (
                      <Button
                        variant={engine.installed ? "outline" : "default"}
                        size="sm"
                        onClick={() => void handleInstall(engine)}
                        disabled={actionBusy}
                      >
                        {actionBusy ? (
                          <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />
                        ) : (
                          <Download aria-hidden data-icon="inline-start" />
                        )}
                        {t("dashboard:agent_cli_install_managed")}
                      </Button>
                    )}
                    {canControlledUpdate && (
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => void handleUpdate(engine)}
                        disabled={actionBusy}
                      >
                        {actionBusy ? (
                          <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />
                        ) : (
                          <RefreshCw aria-hidden data-icon="inline-start" />
                        )}
                        {t("dashboard:agent_cli_update")}
                      </Button>
                    )}
                  </div>
                </div>

                {job && (jobActive || job.status === "failed") && (
                  <div className="flex flex-col gap-1.5 rounded-md border border-border/70 bg-muted/30 p-2.5">
                    <div className="flex items-center justify-between text-xs">
                      <span className="text-muted-foreground">
                        {jobActive
                          ? t("dashboard:agent_cli_job_running", { stage: job.stage })
                          : t("dashboard:agent_cli_job_failed")}
                      </span>
                      <span className="tabular-nums text-muted-foreground">{job.progress_percent}%</span>
                    </div>
                    {jobActive && <Progress value={job.progress_percent} />}
                    {job.error && (
                      <p role="alert" className="text-xs text-destructive wrap-break-word">
                        {job.error}
                      </p>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      <Dialog open={pathTarget !== null} onOpenChange={(open) => !open && !savingPath && setPathTarget(null)}>
        <DialogContent size="default">
          <DialogHeader>
            <DialogTitle>
              {t("dashboard:agent_cli_path_dialog_title", { name: pathTarget?.display_name ?? "" })}
            </DialogTitle>
            <DialogDescription>{t("dashboard:agent_cli_path_dialog_desc")}</DialogDescription>
          </DialogHeader>
          <DialogBody>
            <div className="flex flex-col gap-2">
              <label htmlFor="agent-cli-explicit-path" className="text-sm font-medium">
                {t("dashboard:agent_cli_explicit_path_label")}
              </label>
              <Input
                id="agent-cli-explicit-path"
                mono
                spellCheck={false}
                placeholder="/usr/local/bin/claude"
                value={pathDraft}
                onChange={(e) => setPathDraft(e.target.value)}
                disabled={savingPath}
              />
              <p className="text-xs text-muted-foreground">{t("dashboard:agent_cli_explicit_path_hint")}</p>
            </div>
          </DialogBody>
          <DialogFooter>
            <Button variant="outline" onClick={() => setPathTarget(null)} disabled={savingPath}>
              {t("common:cancel")}
            </Button>
            {pathTarget?.explicit_path && (
              <Button
                variant="outline"
                onClick={() => {
                  setPathDraft("");
                }}
                disabled={savingPath}
              >
                {t("dashboard:agent_cli_clear_path")}
              </Button>
            )}
            <Button onClick={() => void handleSavePath()} disabled={savingPath}>
              {savingPath && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
              {t("common:save")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </section>
  );
}
