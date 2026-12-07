import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2, Plus } from "lucide-react";
import { useTranslation } from "react-i18next";

import { API } from "@/api";
import { AddCredentialModal } from "@/components/agent/AddCredentialModal";
import { CredentialList } from "@/components/agent/CredentialList";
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
import type { CatalogEntryHit } from "@/types";
import type {
  AgentConnection,
  AgentConnectionTier,
  CreateAgentConnectionRequest,
  PresetProvider,
  TestConnectionResponse,
  UpdateAgentConnectionRequest,
} from "@/types/agent-connection";
import { errMsg, voidCall } from "@/utils/async";

export function CredentialsSection() {
  const { t } = useTranslation("dashboard");

  const [connections, setConnections] = useState<AgentConnection[]>([]);
  const [presets, setPresets] = useState<PresetProvider[]>([]);
  const [customSentinelId, setCustomSentinelId] = useState("__custom__");
  const [addModalOpen, setAddModalOpen] = useState(false);
  const [addSession, setAddSession] = useState(0);
  const [busyConnId, setBusyConnId] = useState<number | null>(null);
  const [tierBusyIds, setTierBusyIds] = useState<ReadonlySet<number>>(() => new Set());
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
      const [c, p] = await Promise.all([
        API.listAgentConnections({ signal: controller.signal }),
        API.listAgentPresetProviders({ signal: controller.signal }),
      ]);
      if (controller.signal.aborted) return;
      setConnections(c.connections ?? []);
      setPresets(p.providers ?? []);
      setCustomSentinelId(p.custom_sentinel_id);
    } catch (err) {
      if (controller.signal.aborted) return;
      useAppStore.getState().pushToast(errMsg(err), "error");
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- mount 时异步拉取智能体接入列表后回写
    void loadConnections();
    return () => loadController.current?.abort();
  }, [loadConnections]);

  const afterChange = useCallback(async () => {
    await loadConnections();
    voidCall(useConfigStatusStore.getState().refresh());
  }, [loadConnections]);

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
        billing_mode: req.billing_mode ?? undefined,
        engine_kind: req.engine_kind ?? undefined,
        base_url: req.base_url,
        model: req.model,
        haiku_model: req.haiku_model,
        sonnet_model: req.sonnet_model,
        opus_model: req.opus_model,
        subagent_model: req.subagent_model,
        multiplier: req.multiplier,
        account_ref: req.account_ref,
        account_label: req.account_label,
        plan_tier: req.plan_tier,
        cli_path: req.cli_path,
        cli_args: req.cli_args,
      };
      if (req.api_key) patch.api_key = req.api_key;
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

  const changeTierBinding = useCallback(async (id: number, change: () => Promise<AgentConnection>) => {
    setTierBusyIds((prev) => new Set(prev).add(id));
    try {
      const updated = await change();
      setConnections((prev) => prev.map((c) => (c.id === updated.id ? updated : c)));
    } catch (err) {
      useAppStore.getState().pushToast(errMsg(err), "error");
    } finally {
      setTierBusyIds((prev) => {
        const next = new Set(prev);
        next.delete(id);
        return next;
      });
    }
  }, []);

  const handleBindTier = useCallback(
    (id: number, tier: AgentConnectionTier, entry: CatalogEntryHit) =>
      changeTierBinding(id, () => API.bindAgentConnectionTier(id, tier, `${entry.maker}/${entry.name}`)),
    [changeTierBinding],
  );

  const handleUnbindTier = useCallback(
    (id: number, tier: AgentConnectionTier) =>
      changeTierBinding(id, () => API.unbindAgentConnectionTier(id, tier)),
    [changeTierBinding],
  );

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
        tierBusyIds={tierBusyIds}
        onBindTier={(id, tier, entry) => void handleBindTier(id, tier, entry)}
        onUnbindTier={(id, tier) => void handleUnbindTier(id, tier)}
      />

      <AddCredentialModal
        key={addSession}
        open={addModalOpen}
        presets={presets}
        customSentinelId={customSentinelId}
        onSubmit={handleCreate}
        onClose={() => setAddModalOpen(false)}
      />

      <AddCredentialModal
        key={editingConn?.id ?? "edit-empty"}
        open={editingConn !== null}
        mode="edit"
        presets={presets}
        customSentinelId={customSentinelId}
        initial={
          editingConn
            ? {
                auth_mode: editingConn.auth_mode,
                billing_mode: editingConn.billing_mode,
                protocol: editingConn.protocol ?? "anthropic",
                engine_kind: editingConn.engine_kind,
                preset_id: editingConn.preset_id ?? customSentinelId,
                display_name: editingConn.display_name,
                base_url: editingConn.base_url ?? undefined,
                cli_path: editingConn.cli_path,
                cli_args: editingConn.cli_args,
                state_dir: editingConn.state_dir,
                account_ref: editingConn.account_ref ?? undefined,
                account_label: editingConn.account_label ?? undefined,
                plan_tier: editingConn.plan_tier ?? undefined,
                model: editingConn.model ?? undefined,
                haiku_model: editingConn.haiku_model ?? undefined,
                sonnet_model: editingConn.sonnet_model ?? undefined,
                opus_model: editingConn.opus_model ?? undefined,
                subagent_model: editingConn.subagent_model ?? undefined,
                multiplier: editingConn.multiplier,
              }
            : undefined
        }
        onSubmit={handleUpdate}
        onClose={() => setEditingConn(null)}
      />

      <AlertDialog
        open={deleteTarget !== null}
        onOpenChange={(next) => {
          if (!next && !deletingConn) setDeleteTarget(null);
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
              {deletingConn ? <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" /> : null}
              {t("cred_delete_action")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  );
}
