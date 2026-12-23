import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { enqueueGeneration } from "@/actions/generation";
import { API } from "@/api";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { Dialog, DialogBody, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { useGenerationEstimate, type EstimateState } from "@/hooks/useGenerationEstimate";
import i18n from "@/i18n";
import { useAppStore } from "@/stores/app-store";
import type { AssetSheetStatusRow, GenerationEstimateRequest, GenerationMember, GenerationTarget } from "@/types";
import { errMsg } from "@/utils/async";
import { type SkipReason, memberReceiptText, skipReasonText } from "@/components/shared/generation/generation-text";
import { formatCurrencyAmount } from "@/utils/providers/cost-format";
import { rejectIfAssetBusy } from "./model/assetBusyGuard";
import { useTrackWrite } from "./model/useAssetWrites";

export interface SheetSelection {
  byId: ReadonlyMap<string, AssetSheetStatusRow>;
  derivative?: string;
  allowNavigation: (to: string) => boolean;
  selectLook: (name: string | null, ifSelected?: string) => void;
}

export function sheetPrice(rows: GenerationTarget[], count = 1) {
  const totals = new Map<string, number>();
  let unknown = 0;
  for (const row of rows) {
    if (row.billing_mode === "subscription") continue;
    if (!row.estimated_cost) unknown += count;
    for (const [currency, amount] of Object.entries(row.estimated_cost ?? {})) {
      totals.set(currency, (totals.get(currency) ?? 0) + amount * count);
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

export function sheetReason(reason: SkipReason) {
  return skipReasonText(reason, "assets:sheet_batch_skip.unavailable");
}

export function receiptText(member: GenerationMember) {
  return memberReceiptText(member, sheetReason);
}

export function summarizeReceipts(members: readonly GenerationMember[]) {
  const unique = [...new Set(members.map(receiptText))];
  return unique.join(" · ");
}

export function useSheetGeneration(project: string, id: string, force: boolean, enabled: boolean, count = 1, reset?: () => void) {
  const request = useMemo<GenerationEstimateRequest>(
    () => ({ action: "asset", scope: "single", unit_ids: [id], force, ...(count > 1 ? { count } : {}) }), [id, force, count],
  );
  const quote = useGenerationEstimate(enabled ? request : null);
  return sheetGeneration(project, id, force, quote, count, reset);
}

export function sheetGeneration(project: string, id: string, force: boolean, quote: EstimateState | null, count = 1, reset?: () => void) {
  const estimate = quote?.status === "ready" ? quote.estimate : null;
  const skipped = estimate?.skipped.find(row => row.unit_id === id);
  const target = estimate?.targets.find(row => row.unit_id === id);
  const needsDescription = skipped?.reason === "asset_description_required" || skipped?.reason === "derivative_description_required";
  const loading = quote?.status === "loading";
  const price = loading
    ? i18n.t("dashboard:agent_approval_estimate_loading")
    : target
      ? sheetPrice([target], count)
      : i18n.t("dashboard:agent_approval_estimate_unknown");
  const generate = async () => {
    const { pushToast } = useAppStore.getState();
    try {
      const { generation_batch: batch } = await enqueueGeneration(project, { action: "asset", scope: "single", unit_ids: [id], force, ...(count > 1 ? { count } : {}) });
      const submitted = batch.members.some(m => m.receipt === "submitted" && m.task_id);
      if (submitted) reset?.();
      const text = batch.members.length ? summarizeReceipts(batch.members) : sheetReason({ reason: "reuse" });
      pushToast(text, submitted ? "success" : "info");
    } catch (error) {
      pushToast(errMsg(error), "error");
    }
  };
  return { generate, loading, price: quote ? price : "", skipped, needsDescription };
}

interface KeepSheetProps {
  project: string;
  row: AssetSheetStatusRow;
  disabled: boolean;
}

export function KeepSheet(props: KeepSheetProps) {
  const { project, row } = props;
  if (!row.keep_token || !row.snapshot || row.description === undefined) return null;
  return <KeepSheetReview key={JSON.stringify([project, row.unit_id, row.keep_token, row.snapshot])}
    {...props} token={row.keep_token} snapshot={row.snapshot} />;
}

function KeepSheetReview({ project, row, disabled, token, snapshot }: KeepSheetProps & { token: string; snapshot: string }) {
  const { t } = useTranslation("assets");
  const track = useTrackWrite();
  const [open, setOpen] = useState(false);
  const [preview, setPreview] = useState<"loading" | "loaded" | "failed">("loading");
  const keep = async () => {
    if (preview !== "loaded" || disabled) return;
    const dimension = row.derivative ? "derivative_image" : "image";
    if (rejectIfAssetBusy(dimension, row.asset_type, project, row.unit_id.slice(row.asset_type.length + 1), t)) return;
    try {
      await API.keepAssetSheet(project, row.unit_id, token);
    } catch (error) {
      useAppStore.getState().pushToast(errMsg(error), "error");
    }
    setOpen(false);
    await refreshAfterWrite(project, t);
  };
  return (
    <>
      <Button variant="outline" size="sm" disabled={disabled} onClick={() => { setPreview("loading"); setOpen(true); }}>{t("sheet_keep")}</Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader><DialogTitle>{t("sheet_keep")} · {row.derivative ?? row.name}</DialogTitle></DialogHeader>
          <DialogBody>
            {preview === "failed" ? (
              <div className="flex flex-col items-center gap-2">
                <p role="alert" className="text-sm text-destructive">{t("sheet_preview_failed")}</p>
                <Button variant="outline" onClick={() => setPreview("loading")}>{t("common:reload_page")}</Button>
              </div>
            ) : (
              <img className="aspect-video w-full rounded-lg object-contain" src={API.getFileUrl(project, snapshot, token)}
                alt={row.name} onLoad={() => setPreview("loaded")} onError={() => setPreview("failed")} />
            )}
            <p className="mt-3 whitespace-pre-wrap wrap-anywhere">{row.description || t("no_description")}</p>
          </DialogBody>
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>{t("common:cancel")}</Button>
            <Button disabled={disabled || preview !== "loaded"} onClick={() => void track(keep())}>{t("sheet_keep")}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
