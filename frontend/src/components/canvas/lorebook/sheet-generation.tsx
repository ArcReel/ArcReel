import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { enqueueGeneration } from "@/actions/generation";
import { API } from "@/api";
import { refreshAfterWrite } from "@/components/canvas/shared/refreshAfterWrite";
import { Dialog, DialogBody, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { SKIP_REASON_KEYS, useGenerationEstimate } from "@/hooks/useGenerationEstimate";
import i18n from "@/i18n";
import { useAppStore } from "@/stores/app-store";
import type { AssetSheetStatusRow, GenerationEstimateRequest, GenerationMember, GenerationTarget } from "@/types";
import { errMsg } from "@/utils/async";
import { formatCurrencyAmount } from "@/utils/providers/cost-format";
import { rejectIfAssetBusy } from "./assetBusyGuard";
import { useTrackWrite } from "./useAssetWrites";

export interface SheetSelection {
  rows: AssetSheetStatusRow[];
  derivative?: string;
  allowNavigation: (to: string) => boolean;
  selectLook: (name: string | null) => void;
}

export function sheetPrice(rows: GenerationTarget[]) {
  const totals = new Map<string, number>();
  let unknown = 0;
  for (const row of rows) {
    if (row.billing_mode === "subscription") continue;
    if (!row.estimated_cost) unknown++;
    for (const [currency, amount] of Object.entries(row.estimated_cost ?? {})) {
      totals.set(currency, (totals.get(currency) ?? 0) + amount);
    }
  }
  const cost = Array.from(totals, ([currency, amount]) =>
    formatCurrencyAmount(currency, amount, { maximumFractionDigits: 6 }),
  ).join(" + ");
  if (unknown) return cost
    ? i18n.t("dashboard:agent_approval_estimate_partial", { cost, count: unknown })
    : i18n.t("dashboard:agent_approval_estimate_unknown");
  return cost || i18n.t("workflow:tier_subscription");
}

export function sheetReason(reason: string) {
  const key = SKIP_REASON_KEYS[reason];
  return key ? i18n.t(key) : i18n.t(`workflow:problem_${reason}`, {
    defaultValue: i18n.t("assets:sheet_batch_skip.unavailable"),
  });
}

export function receiptText(member: GenerationMember) {
  if (member.receipt === "conflict") return i18n.t("workflow:problem_generation_active_task_conflict");
  if (member.receipt === "existing" && member.task_id) return i18n.t("assets:sheet_existing");
  if (member.receipt === "submitted" && member.task_id) return i18n.t("assets:sheet_queued");
  return member.problem ? sheetReason(member.problem.code) : i18n.t("assets:sheet_not_submitted");
}

export function useSheetGeneration(project: string, id: string, force: boolean, enabled: boolean) {
  const request = useMemo<GenerationEstimateRequest>(
    () => ({ action: "asset", scope: "single", unit_ids: [id], force }), [id, force],
  );
  const quote = useGenerationEstimate(enabled ? request : null);
  const estimate = quote?.status === "ready" ? quote.estimate : null;
  const skipped = estimate?.skipped[0];
  const needsDescription = skipped?.reason === "asset_description_required" || skipped?.reason === "derivative_description_required";
  const loading = quote?.status === "loading";
  const price = loading
    ? i18n.t("dashboard:agent_approval_estimate_loading")
    : estimate?.targets.length
      ? sheetPrice(estimate.targets)
      : i18n.t("dashboard:agent_approval_estimate_unknown");
  const generate = async () => {
    const { pushToast } = useAppStore.getState();
    try {
      const { generation_batch: batch } = await enqueueGeneration(project, request);
      const member = batch.members[0];
      const submitted = member?.receipt === "submitted" && member.task_id;
      pushToast(member ? receiptText(member) : sheetReason("reuse"), submitted ? "success" : "info");
    } catch (error) {
      pushToast(errMsg(error), "error");
    }
  };
  return { generate, loading, price: enabled ? price : "", skipped, needsDescription };
}

export function KeepSheet({ project, row, disabled }: {
  project: string; row: AssetSheetStatusRow; disabled: boolean;
}) {
  const { t } = useTranslation("assets");
  const track = useTrackWrite();
  const [loaded, setLoaded] = useState(false);
  const [seen, setSeen] = useState<AssetSheetStatusRow>();
  const keep = async (row: AssetSheetStatusRow) => {
    if (!row.keep_token || disabled) return;
    const dimension = row.derivative ? "derivative_image" : "image";
    if (rejectIfAssetBusy(dimension, row.asset_type, project, row.unit_id.slice(row.asset_type.length + 1), t)) return;
    try {
      await API.keepAssetSheet(project, row.unit_id, row.keep_token);
    } catch (error) {
      useAppStore.getState().pushToast(errMsg(error), "error");
    }
    setSeen(undefined);
    await refreshAfterWrite(project, t);
  };
  return (
    <>
      <Button variant="outline" size="sm" disabled={disabled} onClick={() => { setLoaded(false); setSeen(row); }}>{t("sheet_keep")}</Button>
      {seen?.snapshot && (
        <Dialog open onOpenChange={(open) => { if (!open) setSeen(undefined); }}>
          <DialogContent>
            <DialogHeader><DialogTitle>{t("sheet_keep")} · {seen.derivative ?? seen.name}</DialogTitle></DialogHeader>
            <DialogBody>
              <img className="aspect-video w-full rounded-lg object-contain" src={API.getFileUrl(project, seen.snapshot, seen.keep_token ?? null)} alt={seen.name} onLoad={() => setLoaded(true)} />
              <p className="mt-3 whitespace-pre-wrap wrap-anywhere">{seen.description || t("no_description")}</p>
            </DialogBody>
            <DialogFooter>
              <Button variant="outline" onClick={() => setSeen(undefined)}>{t("common:cancel")}</Button>
              <Button disabled={disabled || !loaded} onClick={() => void track(keep(seen))}>{t("sheet_keep")}</Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </>
  );
}
