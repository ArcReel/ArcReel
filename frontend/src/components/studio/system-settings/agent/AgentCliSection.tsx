import { useCallback, useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  FolderCog,
  Loader2,
  RefreshCw,
  Terminal,
  Download,
  ArrowUpCircle,
  X,
} from "lucide-react";
import { useTranslation } from "react-i18next";

import Antigravity from "@lobehub/icons/es/Antigravity/components/Mono";
import Claude from "@lobehub/icons/es/Claude/components/Color";
import Codex from "@lobehub/icons/es/Codex/components/Color";
import Pi from "@lobehub/icons/es/Pi/components/Mono";
import { API } from "@/api";
import { useConfirmLeave, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { TruncatedText } from "@/components/shared/TruncatedText";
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
import { useAuthStore } from "@/stores/auth-store";
import { useAppStore } from "@/stores/app-store";
import type { CliEngineStatus, CliJob, CliResolutionSource } from "@/types";
import { errMsg } from "@/utils/async";
import { StableButtonLabel } from "./StableButtonLabel";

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

function running(job?: CliJob | null) {
  return !!job && !["completed", "cancelled", "failed"].includes(job.phase);
}

function CliRow({ engine, loading, onPath, onJobChange, reload }: {
  engine: CliEngineStatus;
  loading: boolean;
  onPath: () => void;
  onJobChange: (kind: CliEngineStatus["engine_kind"], job: CliJob | null) => void;
  reload: () => Promise<unknown>;
}) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const job = engine.job;
  const kind = engine.engine_kind;
  const Icon = ({ claude_code: Claude, codex: Codex, acp: Antigravity, pi: Pi })[kind] ?? Terminal;
  const active = running(job);
  const ActionIcon = active ? X : engine.installed ? ArrowUpCircle : Download;
  const version = engine.version?.match(/v?\d+(?:\.\d+)+/)?.[0] ?? engine.version;

  useEffect(() => {
    if (!active || pending) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const next = await API.getAgentCliJob(kind, controller.signal);
        if (controller.signal.aborted) return;
        setError("");
        onJobChange(kind, next);
        if (!running(next)) {
          if (next?.phase === "completed") {
            useAppStore.getState().pushToast(t("dashboard:agent_cli_job_completed", { name: engine.display_name }), "success");
          }
          void reload();
          return;
        }
      } catch (err) {
        if (controller.signal.aborted) return;
        setError(errMsg(err));
      }
      timer = setTimeout(() => void poll(), 1000);
    };
    timer = setTimeout(() => void poll(), 700);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [active, engine.display_name, kind, onJobChange, pending, reload, t]);

  const act = async () => {
    setPending(true);
    setError("");
    try {
      const next = active && job
        ? await API.cancelAgentCliJob(kind, job.id)
        : await API.startAgentCliJob(kind, engine.installed ? "update" : "install");
      onJobChange(kind, next);
      if (next.phase === "cancelled") useAppStore.getState().pushToast(t("dashboard:agent_cli_cancelled"));
      if (!running(next)) void reload();
    } catch (err) {
      setError(errMsg(err));
      void reload();
    } finally {
      setPending(false);
    }
  };

  return (
    <article aria-label={engine.display_name} className="surface-raised flex flex-wrap items-center justify-between gap-4 p-5 ring-1 ring-border/60">
      <div className="flex min-w-0 flex-1 basis-64 items-start gap-3">
        <div className="flex size-10 shrink-0 items-center justify-center rounded-xl bg-muted text-muted-foreground">
          <Icon aria-hidden className="size-6" />
        </div>
        <div className="flex min-w-0 flex-1 flex-col gap-1.5">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <h3 className="font-semibold">{engine.display_name}</h3>
            <span role="status" className={`inline-flex items-center gap-1 text-xs ${active ? "text-primary" : engine.installed ? "text-good" : "text-muted-foreground"}`}>
              {active && job ? (
                <><Loader2 aria-hidden className="size-3.5 motion-safe:animate-spin" />{t(`dashboard:agent_cli_phase_${job.phase}`)}</>
              ) : engine.installed ? (
                <><CheckCircle2 aria-hidden className="size-3.5" />{t("dashboard:agent_cli_installed")}</>
              ) : t("dashboard:agent_cli_not_installed")}
            </span>
            {version && <span title={engine.version ?? undefined} className="text-xs text-muted-foreground tabular-nums">{version}</span>}
          </div>
          {engine.resolved_path ? (
            <div className="flex min-w-0 items-center gap-2 text-xs text-muted-foreground">
              <span className="shrink-0">{t(`dashboard:${sourceBadgeKey(engine.resolved_source)}`)}</span>
              <TruncatedText text={engine.resolved_path} className="min-w-0" />
            </div>
          ) : engine.can_install ? (
            <p className="text-xs text-muted-foreground">{t("dashboard:agent_cli_official")}</p>
          ) : engine.manual_install_hint && (
            <details className="text-xs text-muted-foreground">
              <summary className="cursor-pointer">{t("dashboard:agent_cli_channel_manual")}</summary>
              <p className="mt-2 break-all" translate="no">{engine.manual_install_hint}</p>
            </details>
          )}
          {engine.node_available === false && <p className="text-xs text-warn">{t("dashboard:agent_node_missing")}</p>}
          {(error || job?.error) && <p role="alert" className="text-sm text-destructive">
            {error || (job?.error && t(`dashboard:agent_cli_error_${job.error}`))}
          </p>}
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="ghost" size="sm" onClick={onPath} disabled={loading || active || pending}>
          <FolderCog aria-hidden data-icon="inline-start" />
          {t("dashboard:agent_cli_configure_path")}
        </Button>
        {(engine.can_install || active) && (
          <Button variant={active || engine.installed ? "outline" : "default"} size="sm" className="min-w-20"
            onClick={() => void act()} disabled={pending || job?.phase === "publish" || (loading && !active)}>
            {pending ? <Loader2 aria-hidden className="motion-safe:animate-spin" /> : <ActionIcon aria-hidden />}
            <StableButtonLabel active={active} alternate={t("common:cancel")}
              label={t(engine.installed ? "dashboard:agent_cli_update" : "dashboard:agent_cli_install_managed")} />
          </Button>
        )}
      </div>
    </article>
  );
}

// Retain the last probe while this session navigates between settings pages.
let lastProbe: { session: number; engines: CliEngineStatus[] } | undefined;

export function AgentCliSection({ onLoaded }: { onLoaded?: (loaded: boolean) => void }) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [session] = useState(() => useAuthStore.getState().sessionVersion);
  const [statuses, setStatuses] = useState<CliEngineStatus[]>(() => lastProbe?.session === session ? lastProbe.engines : []);
  useEffect(() => {
    lastProbe = { session, engines: statuses };
  }, [session, statuses]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [pathTarget, setPathTarget] = useState<CliEngineStatus | null>(null);
  const [pathDraft, setPathDraft] = useState("");
  const [savingPath, setSavingPath] = useState(false);

  const loadController = useRef<AbortController | null>(null);
  const jobEpochs = useRef(new Map<string, number>());
  const reload = useCallback(async () => {
    loadController.current?.abort();
    const controller = new AbortController();
    loadController.current = controller;
    const { signal } = controller;
    const epochsAtStart = new Map(jobEpochs.current);
    return API.listAgentCliStatuses({ signal }).then(
      ({ engines }) => {
        if (signal.aborted) return;
        // A cached job can advance while the status probe is still in flight.
        const epochsAtEnd = new Map(jobEpochs.current);
        setStatuses((prev) => engines.map((engine) => {
          const kind = engine.engine_kind;
          if (epochsAtEnd.get(kind) === epochsAtStart.get(kind)) return engine;
          const current = prev.find((item) => item.engine_kind === kind);
          return current ? { ...engine, job: current.job } : engine;
        }));
        setLoadError(null);
        setLoading(false);
      },
      (err: unknown) => {
        if (signal.aborted) return;
        setLoadError(errMsg(err));
        setLoading(false);
      },
    );
  }, []);

  useEffect(() => {
    void reload();
    return () => loadController.current?.abort();
  }, [reload]);

  useEffect(() => {
    if (!loading) onLoaded?.(true);
  }, [loading, onLoaded]);

  const openPathDialog = (engine: CliEngineStatus) => {
    setPathTarget(engine);
    setPathDraft(engine.explicit_path ?? "");
  };

  const handleSavePath = async () => {
    if (!pathTarget) return true;
    setSavingPath(true);
    try {
      const updated = await API.setAgentCliPath(pathTarget.engine_kind, pathDraft.trim() || null);
      setStatuses((prev) => prev.map((item) => item.engine_kind === updated.engine_kind ? updated : item));
      setPathTarget(null);
      useAppStore.getState().pushToast(t("dashboard:agent_cli_path_saved"), "success");
      return true;
    } catch (err) {
      useAppStore.getState().pushToast(errMsg(err), "error");
      return false;
    } finally {
      setSavingPath(false);
    }
  };

  const handleJobChange = useCallback((engineKind: CliEngineStatus["engine_kind"], next: CliJob | null) => {
    jobEpochs.current.set(engineKind, (jobEpochs.current.get(engineKind) ?? 0) + 1);
    setStatuses((prev) => prev.map((item) => item.engine_kind === engineKind ? { ...item, job: next } : item));
  }, []);

  const confirmLeave = useConfirmLeave();
  const closePath = () => setPathTarget(null);
  useLeaveGuard({
    scope: "engine-path",
    dirty: pathTarget !== null && pathDraft.trim() !== (pathTarget.explicit_path ?? ""),
    saving: savingPath,
    save: handleSavePath,
    discard: closePath,
  });

  return (
    <section aria-labelledby="agent-cli-section-title" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="agent-cli-section-title" className="text-xl font-semibold tracking-tight">{t("dashboard:agent_cli_section_title")}</h2>
        <Button variant="outline" size="sm" onClick={() => { setLoading(true); void reload(); }} disabled={loading}>
          <RefreshCw aria-hidden data-icon="inline-start" className={loading ? "animate-spin" : undefined} />
          {t(loadError ? "common:retry" : "dashboard:agent_cli_refresh")}
        </Button>
      </div>
      {loadError && <p role="alert" className="text-sm text-destructive">{t("dashboard:load_failed", { message: loadError })}</p>}
      {loading && statuses.length === 0 && <p role="status" className="text-sm text-muted-foreground">{t("common:loading")}</p>}
      {statuses.some((engine) => engine.can_install) && (
        <p className="text-sm text-muted-foreground">{t("dashboard:agent_cli_storage")}</p>
      )}
      {statuses.map((engine) => (
        <CliRow key={engine.engine_kind} engine={engine} loading={loading}
          onPath={() => openPathDialog(engine)}
          onJobChange={handleJobChange}
          reload={reload} />
      ))}

      <Dialog open={pathTarget !== null} onOpenChange={(open) => !open && !savingPath && confirmLeave(closePath, { scope: "engine-path" })}>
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
            <Button variant="outline" onClick={() => confirmLeave(closePath, { scope: "engine-path" })} disabled={savingPath}>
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
