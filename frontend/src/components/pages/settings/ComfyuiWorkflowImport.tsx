import { useEffect, useId, useRef, useState } from "react";
import { Upload } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useLocation } from "wouter";
import { API } from "@/api";
import { endpointSettingsPath } from "@/app-routes";
import i18n from "@/i18n";
import { useAppStore } from "@/stores/app-store";
import { useAuthStore } from "@/stores/auth-store";
import { errMsg } from "@/utils/async";
import { Input } from "@/components/ui/input";
import { EndpointSelect } from "./EndpointSelect";
import { FieldRow } from "./CustomProviderFieldRow";
import { useConfirmLeave, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { Button } from "@/components/ui/button";
import { Dialog, DialogBody, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { useEndpointCatalogStore } from "@/stores/endpoint-catalog-store";
import type { CustomEndpointInfo, ProviderModelItem } from "@/types";
import { ComfyuiEndpointDetail } from "./endpoints/ComfyuiEndpointDetail";
import type { ComfyuiImportDraft } from "./endpoints/comfyui-import";
import { EndpointImport } from "./endpoints/EndpointImport";

function notifyWorkflow(key: string, name: string, available: boolean, open: () => void, sessionVersion: number) {
  if (sessionVersion !== useAuthStore.getState().sessionVersion) return;
  const { pushNotification, removeWorkspaceNotification } = useAppStore.getState();
  const retry = async () => {
    if (sessionVersion !== useAuthStore.getState().sessionVersion) return;
    removeWorkspaceNotification(id);
    const loaded = await useEndpointCatalogStore.getState().refreshAfterWrite(key);
    notifyWorkflow(key, name, loaded, open, sessionVersion);
  };
  const message = available ? "dashboard:provider_workflow_loaded" : "dashboard:provider_workflow_load_failed";
  const id = pushNotification(i18n.t(message, { name, key }), available ? "success" : "warning", {
    scope: "global",
    action: available
      ? { label: i18n.t("dashboard:market_open_endpoint"), onClick: open }
      : { label: i18n.t("common:retry"), onClick: () => void retry() },
  });
}

export function ComfyuiWorkflowImport({ onImported }: { onImported: (workflow: CustomEndpointInfo) => void }) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [pending, setPending] = useState<CustomEndpointInfo | null>(null);
  const sessionVersion = useAuthStore((s) => s.sessionVersion);
  const refreshing = useEndpointCatalogStore((s) => s.loading);
  const [importing, setImporting] = useState(false);
  const [draft, setDraft] = useState<Omit<ComfyuiImportDraft, "token"> | null>(null);
  const scope = useId();
  const confirmLeave = useConfirmLeave();
  const close = () => setDraft(null);
  const [, navigate] = useLocation();
  // 离开保护保存后可能在同一轮更新中卸载，不能等重试弹窗渲染后才登记结果。
  const onLeave = useRef<(() => void) | null>(null);
  useEffect(() => () => {
    onLeave.current?.();
    onLeave.current = null;
  }, []);
  const dismiss = () => {
    onLeave.current = null;
    setPending(null);
  };
  const loadSavedWorkflow = async (record: CustomEndpointInfo) => {
    if (sessionVersion !== useAuthStore.getState().sessionVersion) return;
    const { key, display_name: name } = record;
    const read = useEndpointCatalogStore.getState().refreshAfterWrite(key);
    onLeave.current = () => {
      void read.then((loaded) => notifyWorkflow(key, name, loaded, () => navigate(endpointSettingsPath(key)), sessionVersion));
    };
    const available = await read;
    if (!onLeave.current || sessionVersion !== useAuthStore.getState().sessionVersion) return;
    close();
    if (!available) {
      setPending(record);
      return;
    }
    dismiss();
    onImported(record);
  };
  return (
    <>
      <Button variant="outline" size="sm" onClick={() => setImporting(true)}>
        <Upload aria-hidden data-icon="inline-start" />
        {t("provider_import_workflow")}
      </Button>
      {importing && (
        <EndpointImport
          onCancel={() => setImporting(false)}
          onReview={(next) => {
            setImporting(false);
            setDraft(next);
          }}
        />
      )}
      {draft && (
        <Dialog open onOpenChange={(open) => { if (!open) confirmLeave(close, { scope }); }}>
          <DialogContent size="xl" className="h-[min(54rem,90dvh)]">
            <DialogHeader>
              <DialogTitle>{t("provider_import_workflow")}</DialogTitle>
            </DialogHeader>
            <ComfyuiEndpointDetail
              scope={scope}
              record={null}
              definition={draft.definition}
              initialInference={draft.inference}
              onDiscard={close}
              onSaved={loadSavedWorkflow}
            />
          </DialogContent>
        </Dialog>
      )}
      {pending && (
        <Dialog open onOpenChange={(open) => { if (!open && !refreshing) dismiss(); }}>
          <DialogContent showCloseButton={false}>
            <DialogHeader><DialogTitle>{pending.display_name}</DialogTitle></DialogHeader>
            <DialogBody>
              <p role="alert" className="text-sm text-warn">{t("provider_workflow_refresh_failed")}</p>
            </DialogBody>
            <DialogFooter>
              <Button variant="outline" disabled={refreshing} onClick={dismiss}>{t("common:cancel")}</Button>
              <Button disabled={refreshing} onClick={() => void loadSavedWorkflow(pending)}>{t("common:retry")}</Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </>
  );
}

export function ComfyuiModelDialog({
  providerId, initial, onClose, onAdded,
}: {
  providerId: string;
  initial: CustomEndpointInfo | null;
  onClose: () => void;
  onAdded: (model: ProviderModelItem) => void;
}) {
  const { t } = useTranslation(["dashboard", "common"]);
  const scope = useId();
  const initialEndpoint = initial?.key ?? "";
  const initialName = initial?.display_name ?? "";
  const [endpoint, setEndpoint] = useState(initialEndpoint);
  const [name, setName] = useState(initialName);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const confirmLeave = useConfirmLeave();
  const close = () => confirmLeave(onClose, { scope });
  const save = async () => {
    if (!endpoint || !name.trim()) {
      setError(t(!endpoint ? "cp_model_endpoint_unselected" : "enabled_model_needs_id"));
      return false;
    }
    setSaving(true);
    try {
      const { model } = await API.addProviderModel(providerId, { model_id: name.trim(), endpoint });
      onClose();
      onAdded(model);
      return true;
    } catch (err) {
      setError(errMsg(err));
      return false;
    } finally {
      setSaving(false);
    }
  };
  const dirty = name !== initialName || endpoint !== initialEndpoint;
  useLeaveGuard({ scope, dirty, saving, save, discard: onClose });
  return (
    <Dialog open onOpenChange={(open) => { if (!open) close(); }}>
      <DialogContent>
        <DialogHeader><DialogTitle>{t("pm_add_model")}</DialogTitle></DialogHeader>
        <DialogBody>
          <div className="flex flex-col gap-4">
            <FieldRow label={t("endpoint_label")} htmlFor={scope}>
              <EndpointSelect id={scope} protocol="comfyui" value={endpoint} onChange={setEndpoint} disabled={saving} />
            </FieldRow>
            <FieldRow label={t("model_id_label")} htmlFor={scope + "-model"}>
              <Input id={scope + "-model"} value={name} disabled={saving} onChange={(e) => setName(e.target.value)} />
            </FieldRow>
            {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
          </div>
        </DialogBody>
        <DialogFooter>
          <Button variant="outline" disabled={saving} onClick={close}>{t("common:cancel")}</Button>
          <Button disabled={!name.trim() || !endpoint || saving} onClick={() => void save()}>{t("pm_add_model")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
