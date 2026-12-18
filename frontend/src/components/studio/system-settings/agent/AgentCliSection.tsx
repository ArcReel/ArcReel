import { useCallback, useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  FolderCog,
  Loader2,
  RefreshCw,
  Terminal,
  XCircle,
} from "lucide-react";
import { useTranslation } from "react-i18next";

import { API } from "@/api";
import { useConfirmLeave, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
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
import { useAppStore } from "@/stores/app-store";
import type { CliEngineStatus, CliResolutionSource } from "@/types";
import { errMsg } from "@/utils/async";

function sourceBadgeKey(source: CliResolutionSource): string {
  switch (source) {
    case "explicit":
      return "agent_cli_source_explicit";
    case "path":
      return "agent_cli_source_path";
    default:
      return "agent_cli_source_none";
  }
}

export function AgentCliSection({ onLoaded }: { onLoaded?: (loaded: boolean) => void }) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [statuses, setStatuses] = useState<CliEngineStatus[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [pathTarget, setPathTarget] = useState<CliEngineStatus | null>(null);
  const [pathDraft, setPathDraft] = useState("");
  const [savingPath, setSavingPath] = useState(false);

  const loadController = useRef<AbortController | null>(null);
  const reload = useCallback(async () => {
    loadController.current?.abort();
    const controller = new AbortController();
    loadController.current = controller;
    const { signal } = controller;
    return API.listAgentCliStatuses({ signal }).then(
      ({ engines }) => {
        if (signal.aborted) return;
        setStatuses(engines);
        setLoadError(null);
        setLoading(false);
        return true;
      },
      (err: unknown) => {
        if (signal.aborted) return;
        setLoadError(errMsg(err));
        setLoading(false);
        return false;
      },
    );
  }, []);

  useEffect(() => {
    void reload().then((result) => {
      if (result !== undefined) onLoaded?.(true);
    });
    return () => loadController.current?.abort();
  }, [onLoaded, reload]);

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
      {statuses.map((engine) => (
        <div key={engine.engine_kind} className="flex flex-col gap-3 surface-raised ring-1 ring-border/60 p-4">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="flex min-w-0 flex-1 basis-60 flex-col gap-1.5">
              <div className="flex flex-wrap items-center gap-2">
                <Terminal aria-hidden className="size-4 text-muted-foreground" />
                <span className="font-medium">{engine.engine_kind === "acp" ? "Antigravity / ACP" : engine.display_name}</span>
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
              ) : engine.manual_install_hint ? (
                <p className="text-xs font-mono text-muted-foreground break-all" translate="no">
                  {engine.manual_install_hint}
                </p>
              ) : null}
              {engine.node_available === false && <p className="text-xs text-warn">{t("dashboard:agent_node_missing")}</p>}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <Button variant="outline" size="sm" onClick={() => openPathDialog(engine)} disabled={loading}>
                <FolderCog aria-hidden data-icon="inline-start" />
                {t("dashboard:agent_cli_configure_path")}
              </Button>
            </div>
          </div>
        </div>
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
