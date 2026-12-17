import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  Download,
  Edit3,
  Loader2,
  Lock,
  Plus,
  RotateCcw,
  RotateCw,
  Server,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { useTranslation } from "react-i18next";

import { API } from "@/api";
import { McpImportDialog } from "@/components/studio/system-settings/agent/McpImportDialog";
import { McpServerDialog } from "@/components/studio/system-settings/agent/McpServerDialog";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { Alert, AlertDescription } from "@/components/ui/alert";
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
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { useAppStore } from "@/stores/app-store";
import type {
  CreateMcpServerRequest,
  EffectiveMcpServerItem,
  McpScope,
  McpServerItem,
  UpdateMcpServerRequest,
} from "@/types";
import { errMsg } from "@/utils/async";

interface McpServersSectionProps {
  scope?: McpScope;
  scopeId?: string;
}

export function McpServersSection({ scope = "instance", scopeId = "" }: McpServersSectionProps) {
  const { t } = useTranslation(["dashboard", "common"]);
  const isProjectScope = scope === "project";

  const [servers, setServers] = useState<McpServerItem[]>([]);
  const [effective, setEffective] = useState<EffectiveMcpServerItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busyNames, setBusyNames] = useState<ReadonlySet<string>>(() => new Set());
  const setBusy = (name: string, busy: boolean) =>
    setBusyNames((current) => {
      const next = new Set(current);
      if (busy) next.add(name);
      else next.delete(name);
      return next;
    });

  const [dialogOpen, setDialogOpen] = useState(false);
  const [dialogSession, setDialogSession] = useState(0);
  const [editingServer, setEditingServer] = useState<McpServerItem | null>(null);
  const [importOpen, setImportOpen] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<McpServerItem | null>(null);
  const [deleting, setDeleting] = useState(false);

  const loadController = useRef<AbortController | null>(null);

  const loadServers = useCallback(async () => {
    loadController.current?.abort();
    const controller = new AbortController();
    loadController.current = controller;
    setLoadError(null);
    try {
      const res = await API.listMcpServers(
        isProjectScope
          ? { scope: "project", scope_id: scopeId, project_name: scopeId, include_effective: true }
          : { scope: "instance", scope_id: "", include_effective: true },
        { signal: controller.signal },
      );
      if (controller.signal.aborted) return false;
      setServers(res.servers ?? []);
      setEffective(res.effective ?? []);
      return true;
    } catch (err) {
      if (controller.signal.aborted) return false;
      setLoadError(errMsg(err));
      return false;
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [isProjectScope, scopeId]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- mount 或切换作用域时拉取 MCP 服务列表
    void loadServers();
    return () => loadController.current?.abort();
  }, [loadServers]);

  const localByName = useMemo(() => {
    const map = new Map<string, McpServerItem>();
    for (const s of servers) map.set(s.name, s);
    return map;
  }, [servers]);

  const effectiveNames = new Set(effective.map((item) => item.name));
  const orphanOverrides = servers.filter((row) => !effectiveNames.has(row.name));
  const visibleCount = isProjectScope ? effective.length + orphanOverrides.length : servers.length;

  const openAddDialog = () => {
    setEditingServer(null);
    setDialogSession((n) => n + 1);
    setDialogOpen(true);
  };

  const openEditDialog = (server: McpServerItem) => {
    setEditingServer(server);
    setDialogSession((n) => n + 1);
    setDialogOpen(true);
  };

  const refreshAndNotify = async (message: string) => {
    if (await loadServers()) useAppStore.getState().pushToast(message, "success");
  };

  const handleCreate = async (req: CreateMcpServerRequest) => {
    await API.createMcpServer(req);
    await refreshAndNotify(t("dashboard:mcp_saved_toast"));
  };

  const handleUpdate = async (id: number, req: UpdateMcpServerRequest) => {
    await API.updateMcpServer(id, req);
    await refreshAndNotify(t("dashboard:mcp_saved_toast"));
  };

  const handleToggleInstance = async (server: McpServerItem, checked: boolean) => {
    setBusy(server.name, true);
    try {
      await API.updateMcpServer(server.id, { enabled: checked });
      await loadServers();
    } catch (err) {
      useAppStore.getState().pushToast(errMsg(err), "error");
    } finally {
      setBusy(server.name, false);
    }
  };

  const handleToggleProjectEffective = async (item: EffectiveMcpServerItem, checked: boolean) => {
    setBusy(item.name, true);
    try {
      const local = localByName.get(item.name);
      if (local) {
        await API.updateMcpServer(local.id, { enabled: checked });
      } else {
        await API.createMcpServer({
          name: item.name,
          scope: "project",
          scope_id: scopeId,
          transport: item.transport,
          enabled: checked,
          override_mode: "toggle",
        });
      }
      await loadServers();
    } catch (err) {
      useAppStore.getState().pushToast(errMsg(err), "error");
    } finally {
      setBusy(item.name, false);
    }
  };

  const handleResetProjectOverride = async (local: McpServerItem) => {
    setBusy(local.name, true);
    try {
      await API.deleteMcpServer(local.id);
      await refreshAndNotify(t("dashboard:mcp_override_reset_toast"));
    } catch (err) {
      useAppStore.getState().pushToast(errMsg(err), "error");
    } finally {
      setBusy(local.name, false);
    }
  };

  const handleConfirmDelete = async () => {
    if (!deleteTarget || busyNames.has(deleteTarget.name)) return;
    setBusy(deleteTarget.name, true);
    setDeleting(true);
    try {
      await API.deleteMcpServer(deleteTarget.id);
      setDeleteTarget(null);
      await refreshAndNotify(t("dashboard:mcp_deleted_toast"));
    } catch (err) {
      useAppStore.getState().pushToast(errMsg(err), "error");
    } finally {
      setBusy(deleteTarget.name, false);
      setDeleting(false);
    }
  };

  return (
    <section aria-label={t(isProjectScope ? "dashboard:mcp_project_title" : "dashboard:settings_mcp_servers")} className="flex flex-col gap-6">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex flex-col gap-1">
          {isProjectScope && (
            <h3 className="text-base font-semibold tracking-tight">{t("dashboard:mcp_project_title")}</h3>
          )}
          <p className="text-sm text-muted-foreground">
            {isProjectScope ? t("dashboard:mcp_project_desc") : t("dashboard:mcp_section_desc")}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" size="sm" onClick={() => setImportOpen(true)}>
            <Download aria-hidden data-icon="inline-start" />
            {t("dashboard:mcp_import_button")}
          </Button>
          <Button size="sm" onClick={openAddDialog}>
            <Plus aria-hidden data-icon="inline-start" />
            {t("dashboard:mcp_add_button")}
          </Button>
        </div>
      </header>

      <Alert>
        <ShieldCheck aria-hidden />
        <AlertDescription>{t("dashboard:mcp_builtin_security_notice")}</AlertDescription>
      </Alert>

      {loadError && (
        <div className="flex flex-col items-start gap-2 rounded-lg border border-destructive/40 bg-destructive/5 p-3">
          <p role="alert" className="text-sm text-destructive">
            {t("dashboard:load_failed", { message: loadError })}
          </p>
          <Button variant="outline" size="sm" onClick={() => void loadServers()}>
            <RotateCw aria-hidden data-icon="inline-start" />
            {t("common:retry")}
          </Button>
        </div>
      )}

      {loading ? (
        <div className="flex items-center gap-2 surface-raised ring-1 ring-border/60 p-4 text-sm text-muted-foreground">
          <Loader2 aria-hidden className="size-4 animate-spin" />
          {t("common:loading")}
        </div>
      ) : visibleCount === 0 ? (
        <div className="flex flex-col items-center gap-2 rounded-lg border border-dashed border-border px-4 py-8 text-center">
          <Server aria-hidden className="size-6 text-muted-foreground" />
          <p className="text-sm text-muted-foreground">{t("dashboard:mcp_empty_state")}</p>
        </div>
      ) : isProjectScope ? (
        <div className="flex flex-col gap-3">
          {orphanOverrides.map((row) => (
            <div
              key={row.id}
              className="flex min-w-0 items-center justify-between gap-3 surface-raised ring-1 ring-border/60 p-4"
            >
              <TruncatedText text={row.display_name || row.name} />
              <Button
                variant="outline"
                size="xs"
                disabled={busyNames.has(row.name)}
                onClick={() => void handleResetProjectOverride(row)}
              >
                <RotateCcw aria-hidden data-icon="inline-start" />
                {t("dashboard:mcp_reset_override")}
              </Button>
            </div>
          ))}
          {effective.map((item) => {
            const local = localByName.get(item.name);
            const isOverridden = item.effective_scope === "project" && item.inherited_from_scope === "instance";
            const isProjectOnly = item.effective_scope === "project" && item.inherited_from_scope === null;
            const isBusy = busyNames.has(item.name);
            const secretCount = item.secret_env_keys.length + item.secret_header_keys.length;

            return (
              <div key={item.name} className="flex flex-col gap-2.5 surface-raised ring-1 ring-border/60 p-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="flex min-w-0 flex-1 flex-col gap-1.5">
                    <div className="flex min-w-0 flex-wrap items-center gap-2">
                      <TruncatedText className="font-medium" text={item.display_name || item.name} />
                      {item.display_name && (
                        <TruncatedText className="text-xs text-muted-foreground" text={item.name} />
                      )}
                      <Badge variant="secondary">{item.transport}</Badge>
                      {isOverridden ? (
                        <Badge variant="outline">{t("dashboard:mcp_scope_project_override")}</Badge>
                      ) : isProjectOnly ? (
                        <Badge variant="outline">{t("dashboard:mcp_scope_project")}</Badge>
                      ) : (
                          <Badge variant="outline">{t("dashboard:mcp_scope_inherited")}</Badge>
                        )}
                        {secretCount > 0 && (
                          <Badge variant="outline">
                            <Lock aria-hidden />
                            {t("dashboard:mcp_secret_count", { count: secretCount })}
                          </Badge>
                        )}
                        {item.needs_secrets && (
                          <Badge variant="destructive">
                            <AlertTriangle aria-hidden />
                            {t("dashboard:mcp_needs_secrets_badge")}
                          </Badge>
                        )}
                      </div>
                      <TruncatedText
                        text={
                          item.transport === "http" ? (item.url ?? "") : [item.command ?? "", ...item.args].join(" ")
                        }
                        className="text-xs text-muted-foreground"
                      />
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      <Switch
                        aria-label={t("dashboard:mcp_toggle_aria", { name: item.name })}
                        checked={item.enabled}
                        onCheckedChange={(checked) => void handleToggleProjectEffective(item, checked)}
                        disabled={isBusy}
                      />
                      {isOverridden && local && (
                        <Button
                          variant="outline"
                          size="xs"
                          onClick={() => void handleResetProjectOverride(local)}
                          disabled={isBusy}
                        >
                          <RotateCcw aria-hidden data-icon="inline-start" />
                          {t("dashboard:mcp_reset_override")}
                        </Button>
                      )}
                      {local?.override_mode === "define" && (
                        <Button variant="outline" size="xs" onClick={() => openEditDialog(local)} disabled={isBusy}>
                          <Edit3 aria-hidden data-icon="inline-start" />
                          {t("common:edit")}
                        </Button>
                      )}
                      {isProjectOnly && local && (
                        <Button variant="outline" size="xs" onClick={() => setDeleteTarget(local)} disabled={isBusy}>
                          <Trash2 aria-hidden data-icon="inline-start" />
                          {t("common:delete")}
                        </Button>
                      )}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
      ) : (
        <div className="flex flex-col gap-3">
          {servers.map((server) => {
            const isBusy = busyNames.has(server.name);
            const secretCount = server.secret_env_keys.length + server.secret_header_keys.length;
            return (
              <div key={server.id} className="flex flex-col gap-2.5 surface-raised ring-1 ring-border/60 p-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="flex min-w-0 flex-1 flex-col gap-1.5">
                    <div className="flex min-w-0 flex-wrap items-center gap-2">
                      <TruncatedText className="font-medium" text={server.display_name || server.name} />
                      {server.display_name && (
                        <TruncatedText className="text-xs text-muted-foreground" text={server.name} />
                      )}
                      <Badge variant="secondary">{server.transport}</Badge>
                      {server.oauth.enabled && <Badge variant="outline">OAuth</Badge>}
                      {secretCount > 0 && (
                        <Badge variant="outline">
                          <Lock aria-hidden />
                          {t("dashboard:mcp_secret_count", { count: secretCount })}
                        </Badge>
                      )}
                      {server.needs_secrets && (
                        <Badge variant="destructive">
                          <AlertTriangle aria-hidden />
                          {t("dashboard:mcp_needs_secrets_badge")}
                        </Badge>
                      )}
                    </div>
                    <TruncatedText
                      text={
                        server.transport === "http"
                          ? (server.url ?? "")
                          : [server.command ?? "", ...server.args].join(" ")
                      }
                      className="text-xs text-muted-foreground"
                    />
                    {server.needs_secrets && server.missing_secret_keys.length > 0 && (
                      <p className="text-xs text-warn wrap-break-word">
                        {t("dashboard:mcp_missing_secrets_hint", {
                          keys: server.missing_secret_keys.join(", "),
                        })}
                      </p>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <Switch
                      aria-label={t("dashboard:mcp_toggle_aria", { name: server.name })}
                      checked={server.enabled}
                      onCheckedChange={(checked) => void handleToggleInstance(server, checked)}
                      disabled={isBusy}
                    />
                    <Button variant="outline" size="xs" onClick={() => openEditDialog(server)} disabled={isBusy}>
                      <Edit3 aria-hidden data-icon="inline-start" />
                      {t("common:edit")}
                    </Button>
                    <Button variant="outline" size="xs" onClick={() => setDeleteTarget(server)} disabled={isBusy}>
                      <Trash2 aria-hidden data-icon="inline-start" />
                      {t("common:delete")}
                    </Button>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}

      <McpServerDialog
        key={`${dialogSession}-${editingServer?.id ?? "new"}`}
        open={dialogOpen}
        onOpenChange={setDialogOpen}
        scope={scope}
        scopeId={scopeId}
        initial={editingServer}
        onSaveCreate={handleCreate}
        onSaveUpdate={handleUpdate}
      />

      {importOpen && (
        <McpImportDialog
          open={importOpen}
          onOpenChange={setImportOpen}
          scope={scope}
          scopeId={scopeId}
          onImported={loadServers}
          refreshError={loadError}
        />
      )}

      <AlertDialog open={deleteTarget !== null} onOpenChange={(open) => !open && !deleting && setDeleteTarget(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("dashboard:mcp_delete_title")}</AlertDialogTitle>
          </AlertDialogHeader>
          <AlertDialogBody tabIndex={0} role="region" aria-label={t("dashboard:mcp_delete_title")}>
            <AlertDialogDescription className="wrap-break-word">
              {t("dashboard:mcp_delete_desc", { name: deleteTarget?.display_name || deleteTarget?.name || "" })}
            </AlertDialogDescription>
          </AlertDialogBody>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleting}>{t("common:cancel")}</AlertDialogCancel>
            <AlertDialogAction variant="destructive" onClick={() => void handleConfirmDelete()} disabled={deleting}>
              {deleting && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
              {t("common:delete")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  );
}
