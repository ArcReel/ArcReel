import { useCallback, useEffect, useState } from "react";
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
import { useHarnessStatusStore } from "@/stores/harness-status-store";
import { useAppStore } from "@/stores/app-store";
import type { CliEngineStatus } from "@/types";
import { errMsg } from "@/utils/async";
import { formatDate } from "@/utils/date-format";
import { SettingCard } from "../SettingRows";
import { useHarnessJob } from "./useHarnessJob";

function CliRow({ engine, loading, onPath }: {
  engine: CliEngineStatus;
  loading: boolean;
  onPath: () => void;
}) {
  const { t } = useTranslation(["dashboard", "common"]);
  const { active, pending, error, phase, disabled, act } = useHarnessJob(engine);
  const job = engine.job;
  const kind = engine.engine_kind;
  const Icon = ({ claude_code: Claude, codex: Codex, acp: Antigravity, pi: Pi })[kind] ?? Terminal;
  const updateAvailable = engine.installed && engine.update_status === "update_available";
  const retry = engine.installed && job?.phase === "failed";
  const canAct = engine.can_install && (!engine.installed || updateAvailable || retry);
  const manualUpdate = updateAvailable && !engine.can_install;
  const ActionIcon = active ? X : engine.installed ? ArrowUpCircle : Download;
  const version = engine.version?.match(/v?\d+(?:\.\d+)+/)?.[0] ?? engine.version;

  return (
    <article aria-label={engine.display_name} className="flex flex-wrap items-center justify-between gap-4 p-4">
      <div className="flex min-w-0 flex-1 basis-64 items-start gap-3">
        <div className="flex size-10 shrink-0 items-center justify-center rounded-xl bg-muted text-muted-foreground">
          <Icon aria-hidden className="size-6" />
        </div>
        <div className="flex min-w-0 flex-1 flex-col gap-1.5">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <h3 className="font-semibold">{engine.display_name}</h3>
            <span role="status" className="inline-flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground tabular-nums">
              {phase ? (
                <span className="inline-flex items-center gap-1 text-primary">
                  <Loader2 aria-hidden className="size-3.5 motion-safe:animate-spin" />
                  {phase}
                </span>
              ) : engine.installed ? (
                !updateAvailable && <CheckCircle2 aria-hidden className="size-3.5 text-good" />
              ) : t("dashboard:agent_cli_not_installed")}
              {version && <span>{version}</span>}
              {!active && engine.installed && (
                updateAvailable ? (
                  <>
                    {engine.latest_version && <span className="font-medium text-primary">→ {engine.latest_version}</span>}
                    <Badge className="bg-primary/10 text-primary">{t("dashboard:agent_cli_update_available")}</Badge>
                  </>
                ) : engine.update_status === "check_failed" ? t("dashboard:agent_cli_check_failed")
                  : engine.update_status === "up_to_date" ? t("dashboard:agent_cli_up_to_date")
                  : t("dashboard:agent_cli_installed")
              )}
            </span>
          </div>
          {engine.installed ? (
            <Badge variant="outline" className="w-fit">{t(`dashboard:agent_cli_source_${engine.resolved_source}`)}</Badge>
          ) : engine.can_install && (
            <p className="text-xs text-muted-foreground">{t("dashboard:agent_cli_official")}</p>
          )}
          {canAct && engine.resolved_source === "path" && (
            <p className="text-xs text-muted-foreground">{t("dashboard:agent_cli_path_update_hint")}</p>
          )}
          {manualUpdate && engine.resolved_source === "explicit" ? (
            <p className="text-xs text-muted-foreground">{t("dashboard:agent_cli_explicit_update_hint")}</p>
          ) : manualUpdate && kind === "acp" ? (
            <p className="text-xs text-muted-foreground">{t("dashboard:agent_cli_agy_auto_update")}</p>
          ) : !engine.can_install && (!engine.installed || manualUpdate) && engine.manual_install_hint && (
            <details className="text-xs text-muted-foreground">
              <summary className="cursor-pointer">{t(manualUpdate ? "dashboard:agent_cli_manual_update" : "dashboard:agent_cli_channel_manual")}</summary>
              <code className="mt-2 block break-all" translate="no">{engine.manual_install_hint}</code>
            </details>
          )}
          {engine.node_available === false && <p className="text-xs text-warn">{t("dashboard:agent_node_missing")}</p>}
          {error && <p role="alert" className="text-sm wrap-anywhere text-destructive">{error}</p>}
        </div>
      </div>
      <div className="ml-auto flex flex-wrap items-center justify-end gap-2">
        {(active || canAct) && (
          <Button variant={active ? "outline" : "default"} size="sm" className="min-w-20"
            onClick={act} disabled={disabled || (loading && !active)}>
            {pending ? <Loader2 aria-hidden className="motion-safe:animate-spin" /> : <ActionIcon aria-hidden />}
            {active ? t("common:cancel") : retry ? t("common:retry")
              : t(engine.installed ? "dashboard:agent_cli_update" : "dashboard:agent_cli_install_managed")}
          </Button>
        )}
        <Button variant="ghost" size="sm" onClick={onPath} disabled={loading || active || pending}>
          <FolderCog aria-hidden data-icon="inline-start" />
          {t("dashboard:agent_cli_configure_path")}
        </Button>
      </div>
    </article>
  );
}

export function AgentCliSection() {
  const { t, i18n } = useTranslation(["dashboard", "common"]);
  const engines = useHarnessStatusStore((s) => s.engines);
  const loading = useHarnessStatusStore((s) => s.loading);
  const checkingUpdates = useHarnessStatusStore((s) => s.checkingUpdates);
  const loadError = useHarnessStatusStore((s) => s.error);
  const loadStatus = useHarnessStatusStore((s) => s.loadStatus);
  const checkUpdates = useHarnessStatusStore((s) => s.checkUpdates);
  const updateEngine = useHarnessStatusStore((s) => s.updateEngine);
  const [pathTarget, setPathTarget] = useState<CliEngineStatus | null>(null);
  const [pathOpen, setPathOpen] = useState(false);
  const [pathDraft, setPathDraft] = useState("");
  const [savingPath, setSavingPath] = useState(false);
  const installed = engines.filter(engine => engine.installed);
  const checkedAt = installed.map(engine => engine.checked_at ?? "").sort().at(-1);
  const available = installed.filter(engine => engine.update_status === "update_available").length;
  const allCurrent = installed.every(engine => engine.update_status === "up_to_date");

  const load = useCallback(async () => {
    if (!await loadStatus()) return;
    void checkUpdates({ force: false });
  }, [loadStatus, checkUpdates]);

  useEffect(() => {
    void load();
  }, [load]);

  const check = async () => {
    if (loadError) return load();
    if (!await checkUpdates({ force: true })) {
      useAppStore.getState().pushToast(t("dashboard:agent_cli_check_failed"), "error");
    }
  };

  const openPathDialog = (engine: CliEngineStatus) => {
    setPathTarget(engine);
    setPathDraft(engine.explicit_path ?? "");
    setPathOpen(true);
  };
  const closePath = () => setPathOpen(false);

  const handleSavePath = async () => {
    if (!pathTarget) return true;
    setSavingPath(true);
    try {
      const updated = await API.setAgentCliPath(pathTarget.engine_kind, pathDraft.trim() || null);
      updateEngine(updated);
      closePath();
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
  useLeaveGuard({
    scope: "engine-path",
    dirty: pathOpen && pathDraft.trim() !== (pathTarget?.explicit_path ?? ""),
    saving: savingPath,
    save: handleSavePath,
    discard: closePath,
  });

  return (
    <section aria-labelledby="agent-cli-section-title" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-1 basis-64 flex-col gap-1">
          <h2 id="agent-cli-section-title" className="text-xl font-semibold tracking-tight">{t("dashboard:agent_cli_section_title")}</h2>
          <p className="text-sm text-muted-foreground">{t("dashboard:agent_cli_storage")}</p>
        </div>
        <Button variant="outline" size="sm" onClick={() => void check()} disabled={loading || checkingUpdates}>
          <RefreshCw aria-hidden data-icon="inline-start" className={checkingUpdates ? "motion-safe:animate-spin" : undefined} />
          {loadError ? t("common:retry") : t(checkingUpdates ? "dashboard:agent_cli_checking_updates" : "dashboard:agent_cli_check_updates")}
        </Button>
      </div>
      {loadError && <p role="alert" className="text-sm text-destructive">{t("dashboard:load_failed", { message: loadError })}</p>}
      {loading && engines.length === 0 && <p role="status" className="text-sm text-muted-foreground">{t("common:loading")}</p>}
      {engines.length > 0 && (
        <SettingCard>
          {engines.map(engine => (
            <CliRow key={engine.engine_kind} engine={engine} loading={loading} onPath={() => openPathDialog(engine)} />
          ))}
          {checkedAt && (
            <div className="flex flex-wrap items-center justify-end gap-x-3 gap-y-1 px-4 py-2.5 text-xs text-muted-foreground">
              {available > 0 && <span>{t("dashboard:agent_cli_updates_available", { count: available })}</span>}
              {allCurrent && <span>{t("dashboard:agent_cli_all_up_to_date")}</span>}
              <time dateTime={checkedAt}>
                {t("dashboard:agent_cli_checked_at", {
                  time: formatDate(checkedAt, i18n.language, { dateStyle: "short", timeStyle: "short" }),
                })}
              </time>
            </div>
          )}
        </SettingCard>
      )}

      <Dialog
        open={pathOpen}
        onOpenChange={(open) => !open && !savingPath && confirmLeave(closePath, { scope: "engine-path" })}
        onOpenChangeComplete={(open) => { if (!open) setPathTarget(null); }}
      >
        <DialogContent size="default">
          <DialogHeader>
            <DialogTitle>
              {t("dashboard:agent_cli_path_dialog_title", { name: pathTarget?.display_name ?? "" })}
            </DialogTitle>
            <DialogDescription>{t("dashboard:agent_cli_path_dialog_desc")}</DialogDescription>
          </DialogHeader>
          <DialogBody>
            {pathTarget?.resolved_path && (
              <div className="mb-4 space-y-2 rounded-lg bg-muted p-3">
                <div className="flex flex-wrap items-center gap-2 text-sm font-medium">
                  {t("dashboard:agent_cli_current_path_label")}
                  <Badge variant="outline">{t(`dashboard:agent_cli_source_${pathTarget.resolved_source}`)}</Badge>
                </div>
                <code className="block font-mono text-xs break-all select-all" translate="no">{pathTarget.resolved_path}</code>
              </div>
            )}
            <div className="flex flex-col gap-2">
              <label htmlFor="agent-cli-explicit-path" className="text-sm font-medium">
                {t("dashboard:agent_cli_explicit_path_label")}
              </label>
              <Input
                id="agent-cli-explicit-path"
                mono
                spellCheck={false}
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
