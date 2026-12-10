import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2, Plus } from "lucide-react";
import { Trans, useTranslation } from "react-i18next";
import { Link } from "wouter";

import { API } from "@/api";
import { settingsSectionPath } from "@/app-routes";
import { AddCredentialModal } from "@/components/agent-settings/AddCredentialModal";
import { CredentialList } from "@/components/agent-settings/CredentialList";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { useAppStore } from "@/stores/app-store";
import { useConfigStatusStore } from "@/stores/config-status-store";
import type {
  AgentConnection,
  CreateAgentConnectionRequest,
  TestConnectionResponse,
  UpdateAgentConnectionRequest,
} from "@/types/agent/agent-connection";
import { errMsg, voidCall } from "@/utils/async";

export function CredentialsSection({ onChange }: { onChange?: () => void }) {
  const { t } = useTranslation("dashboard");

  const [connections, setConnections] = useState<AgentConnection[]>([]);
  const [addModalOpen, setAddModalOpen] = useState(false);
  const [addSession, setAddSession] = useState(0);
  const [busyConnId, setBusyConnId] = useState<number | null>(null);
  const [testResult, setTestResult] = useState<TestConnectionResponse | null>(null);
  const [testedConnId, setTestedConnId] = useState<number | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<AgentConnection | null>(null);
  const [deletingConn, setDeletingConn] = useState(false);
  const [editingConn, setEditingConn] = useState<AgentConnection | null>(null);

  const loadController = useRef<AbortController | null>(null);
  const loadConnections = useCallback(async () => {
    loadController.current?.abort();
    const controller = new AbortController();
    loadController.current = controller;
    try {
      const c = await API.listAgentConnections({ signal: controller.signal });
      if (controller.signal.aborted) return;
      setConnections(c.connections ?? []);
    } catch (err) {
      if (controller.signal.aborted) return;
      useAppStore.getState().pushToast(errMsg(err), "error");
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- mount 时异步拉取智能体直连接入列表后回写
    void loadConnections();
    return () => loadController.current?.abort();
  }, [loadConnections]);

  const afterChange = useCallback(async () => {
    await loadConnections();
    onChange?.();
    voidCall(useConfigStatusStore.getState().refresh());
  }, [loadConnections, onChange]);

  const handleCreate = useCallback(
    async (req: CreateAgentConnectionRequest) => {
      await API.createAgentConnection(req);
      await afterChange();
    },
    [afterChange],
  );

  const handleUpdate = useCallback(
    async (req: CreateAgentConnectionRequest) => {
      if (editingConn == null) return;
      const patch: UpdateAgentConnectionRequest = {
        display_name: req.display_name,
        engine_kind: req.engine_kind ?? undefined,
        model: req.model,
        account_ref: req.account_ref,
        account_label: req.account_label,
        plan_tier: req.plan_tier,
        cli_path: req.cli_path,
        cli_args: req.cli_args,
      };
      await API.updateAgentConnection(editingConn.id, patch);
      await afterChange();
    },
    [editingConn, afterChange],
  );

  const handleActivate = useCallback(
    async (id: number) => {
      setBusyConnId(id);
      try {
        await API.activateAgentConnection(id);
        await afterChange();
      } catch (err) {
        useAppStore.getState().pushToast(errMsg(err), "error");
      } finally {
        setBusyConnId(null);
      }
    },
    [afterChange],
  );

  const handleTest = useCallback(async (id: number) => {
    setBusyConnId(id);
    setTestResult(null);
    setTestedConnId(id);
    try {
      setTestResult(await API.testAgentConnection(id));
    } catch (err) {
      useAppStore.getState().pushToast(errMsg(err), "error");
    } finally {
      setBusyConnId(null);
    }
  }, []);

  const confirmDelete = useCallback(async () => {
    if (deleteTarget == null) return;
    setDeletingConn(true);
    try {
      await API.deleteAgentConnection(deleteTarget.id);
      await afterChange();
      setDeleteTarget(null);
    } catch (err) {
      useAppStore.getState().pushToast(errMsg(err), "error");
    } finally {
      setDeletingConn(false);
    }
  }, [deleteTarget, afterChange]);

  return (
    <section aria-labelledby="agent-connections-title" className="flex flex-col gap-4">
      <div className="flex items-start justify-between gap-4">
        <div className="flex min-w-0 flex-col gap-1">
          <h3 id="agent-connections-title" className="text-base font-medium">
            {t("agent_credentials")}
          </h3>
          <p className="text-sm text-muted-foreground">{t("agent_providers_desc")}</p>
          <p className="text-xs text-muted-foreground">
            <Trans
              t={t}
              i18nKey="agent_api_providers_redirect_hint"
              components={{
                providers: (
                  <Link
                    href={settingsSectionPath("providers")}
                    className="text-primary underline-offset-4 hover:underline"
                  />
                ),
              }}
            />
          </p>
        </div>
        <Button
          variant="outline"
          onClick={() => {
            setAddSession((n) => n + 1);
            setAddModalOpen(true);
          }}
          className="shrink-0"
        >
          <Plus aria-hidden data-icon="inline-start" />
          {t("add_credential")}
        </Button>
      </div>

      <CredentialList
        credentials={connections}
        busyId={busyConnId}
        testedId={testedConnId}
        testResult={testResult}
        onActivate={(id) => void handleActivate(id)}
        onTest={(id) => void handleTest(id)}
        onEdit={setEditingConn}
        onDelete={setDeleteTarget}
      />

      <AddCredentialModal
        key={addSession}
        open={addModalOpen}
        onSubmit={handleCreate}
        onClose={() => setAddModalOpen(false)}
      />

      <AddCredentialModal
        key={editingConn?.id ?? "edit-empty"}
        open={editingConn !== null}
        mode="edit"
        initial={
          editingConn
            ? {
                auth_mode: editingConn.auth_mode,
                billing_mode: editingConn.billing_mode,
                engine_kind: editingConn.engine_kind,
                preset_id: editingConn.preset_id ?? undefined,
                display_name: editingConn.display_name,
                cli_path: editingConn.cli_path,
                cli_args: editingConn.cli_args,
                state_dir: editingConn.state_dir,
                account_ref: editingConn.account_ref ?? undefined,
                account_label: editingConn.account_label ?? undefined,
                plan_tier: editingConn.plan_tier ?? undefined,
                model: editingConn.model ?? undefined,
              }
            : undefined
        }
        onSubmit={handleUpdate}
        onClose={() => setEditingConn(null)}
      />

      <AlertDialog
        open={deleteTarget !== null}
        onOpenChange={(open) => {
          if (!open && !deletingConn) setDeleteTarget(null);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("cred_delete_confirm_title")}</AlertDialogTitle>
            <AlertDialogDescription>
              {t("cred_delete_confirm", { name: deleteTarget?.display_name ?? "" })}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deletingConn}>{t("common:cancel")}</AlertDialogCancel>
            <AlertDialogAction variant="destructive" disabled={deletingConn} onClick={() => void confirmDelete()}>
              {deletingConn && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
              {t("cred_delete_action")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  );
}
