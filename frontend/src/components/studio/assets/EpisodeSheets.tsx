import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Sparkles } from "lucide-react";
import { API } from "@/api";
import { receiptText, sheetPrice, sheetReason } from "@/components/canvas/lorebook/sheet-generation";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog, DialogBody, DialogClose, DialogContent, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import type { GenerationEstimate } from "@/types";
import { errMsg } from "@/utils/async";
import { STUDIO_ASSET_TYPES } from "../studio-location";
import { useBatchReceipt } from "../useBatchReceipt";

function name(id: string) {
  return id.split("/").slice(1).join(" / ");
}

export function EpisodeSheets({ project, episode, onClose }: {
  project: string; episode: number; onClose: () => void;
}) {
  const { t } = useTranslation(["assets", "common", "dashboard"]);
  const [estimate, setEstimate] = useState<GenerationEstimate>();
  const [error, setError] = useState("");
  const [selected, setSelected] = useState(new Set<string>());
  const { busy, receipt, submit } = useBatchReceipt<Map<string, string>>(project, JSON.stringify([project, episode]));

  // 打开时冻结候选清单。执行只传勾选项，外窗补齐的项目由提交回执说明。
  useEffect(() => {
    const controller = new AbortController();
    void API.estimateGeneration(project, { action: "asset", scope: "batch", episode_id: episode }, { signal: controller.signal })
      .then((result) => {
        if (controller.signal.aborted) return;
        setEstimate(result);
        setSelected(new Set(result.targets.map((row) => row.unit_id)));
      })
      .catch((e) => { if (!controller.signal.aborted) setError(errMsg(e)); });
    return () => controller.abort();
  }, [project, episode]);

  const targets = estimate?.targets ?? [];
  const picked = targets.filter((row) => selected.has(row.unit_id));
  const skipped = estimate?.skipped ?? [];
  const toggle = (id: string, checked: boolean) => {
    const next = new Set(selected);
    if (checked) next.add(id);
    else {
      next.delete(id);
      for (const row of targets) if (row.depends_on === id) next.delete(row.unit_id);
    }
    setSelected(next);
  };
  const generate = () => {
    const unit_ids = picked.map((row) => row.unit_id);
    void submit({ action: "asset", scope: "batch", episode_id: episode, unit_ids }, ({ generation_batch: batch }) => {
      const receipts = new Map(batch.members.map((row) => [row.unit_id, receiptText(row)]));
      for (const row of batch.skipped) receipts.set(row.unit_id, sheetReason("reuse"));
      return receipts;
    }, (receipts) => {
      const [type, ...parts] = unit_ids[0].split("/");
      const asset = STUDIO_ASSET_TYPES.find((value) => value === type);
      const lines = picked.map(({ unit_id, shots }) =>
        [name(unit_id), ...(shots ?? []), receipts.get(unit_id) ?? t("sheet_not_submitted")].join(" · "));
      return {
        text: [`${t("sheet_receipt")} · ${t("dashboard:studio_episode_number", { episode })}`, ...lines].join("\n"),
        target: asset ? { kind: "asset", asset_type: asset, asset_id: parts.join("/") } : { kind: "episode", episode_id: episode },
      };
    });
  };
  return (
    <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose(); }}>
      <DialogContent className="max-w-xl">
        <DialogHeader>
          <DialogTitle>{t(receipt ? "sheet_receipt" : "sheet_fill")} · {t("dashboard:studio_episode_number", { episode })}</DialogTitle>
        </DialogHeader>
        <DialogBody>
          {error ? <p role="alert" className="text-destructive">{error}</p> : !estimate ? t("sheet_batch_loading") : null}
          {estimate && !targets.length && <p className="text-sm">{t(skipped.length ? "sheet_batch_nothing" : "sheet_no_refs")}</p>}
          <ul className="divide-y divide-border">
            {(receipt ? picked : targets).map((row) => {
              const id = row.unit_id;
              const disabled = !!row.depends_on && !selected.has(row.depends_on);
              return (
                <li key={id}>
                  <label className="flex items-center gap-3 py-3 text-sm">
                    {!receipt && <Checkbox disabled={busy || disabled} checked={selected.has(id)}
                      aria-label={name(id)} onCheckedChange={(value) => toggle(id, value)} />}
                    <span className="flex min-w-0 flex-1 flex-col gap-1 wrap-anywhere">
                      <span className="font-medium">{name(id)}</span>
                      <span className="text-xs text-muted-foreground">{row.shots?.join(" · ")}</span>
                      {!receipt && row.depends_on && (
                        <span className="text-xs text-muted-foreground">{t("sheet_batch_after_owner", { owner: name(row.depends_on) })}</span>
                      )}
                    </span>
                    <span className="max-w-1/2 text-right text-xs tabular-nums wrap-anywhere">
                      {receipt ? receipt.get(id) ?? t("sheet_not_submitted") : sheetPrice([row])}
                    </span>
                  </label>
                </li>
              );
            })}
          </ul>
          {!receipt && skipped.length > 0 && (
            <details className="mt-3 text-xs text-muted-foreground">
              <summary className="cursor-pointer">{t("sheet_batch_skipped", { count: skipped.length })}</summary>
              {skipped.map((row) => <p key={row.unit_id} className="mt-2 wrap-anywhere">
                {name(row.unit_id)} · {row.shots?.join(" · ")} · {sheetReason(row.reason)}
              </p>)}
            </details>
          )}
        </DialogBody>
        <DialogFooter>
          <DialogClose render={<Button variant="outline" disabled={busy} />}>{t(receipt || !targets.length ? "common:close" : "common:cancel")}</DialogClose>
          {!receipt && targets.length > 0 &&
            <Button disabled={busy || !picked.length} onClick={generate} className="h-auto whitespace-normal">
              <Sparkles aria-hidden />{busy ? t("sheet_batch_submitting") : t("sheet_fill_selected", { count: picked.length })}
              {!!picked.length && <span className="tabular-nums">{sheetPrice(picked)}</span>}
            </Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
