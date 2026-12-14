import { useId, useState } from "react";
import { Upload } from "lucide-react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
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

export function ComfyuiWorkflowImport({ onImported }: { onImported: (workflow: CustomEndpointInfo) => void }) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [pending, setPending] = useState<CustomEndpointInfo | null>(null);
  const refreshing = useEndpointCatalogStore((s) => s.loading);
  const [importing, setImporting] = useState(false);
  const [draft, setDraft] = useState<Omit<ComfyuiImportDraft, "token"> | null>(null);
  const scope = useId();
  const confirmLeave = useConfirmLeave();
  const close = () => setDraft(null);
  const loadSavedWorkflow = async (record: CustomEndpointInfo) => {
    await useEndpointCatalogStore.getState().refresh();
    close();
    if (!useEndpointCatalogStore.getState().endpoints.some((item) => item.key === record.key)) {
      setPending(record);
      return;
    }
    setPending(null);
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
        <Dialog open onOpenChange={(open) => { if (!open && !refreshing) setPending(null); }}>
          <DialogContent showCloseButton={false}>
            <DialogHeader><DialogTitle>{pending.display_name}</DialogTitle></DialogHeader>
            <DialogBody>
              <p role="alert" className="text-sm text-warn">{t("provider_workflow_refresh_failed")}</p>
            </DialogBody>
            <DialogFooter>
              <Button variant="outline" disabled={refreshing} onClick={() => setPending(null)}>{t("common:cancel")}</Button>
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
  const [endpoint, setEndpoint] = useState(initial?.key ?? "");
  const [name, setName] = useState(initial?.display_name ?? "");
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
  useLeaveGuard({ scope, dirty: !!name || !!endpoint, saving, save, discard: onClose });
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
