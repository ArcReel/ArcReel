import { CandidateCount, CandidateEstimate } from "../shared/CandidateControls";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Sparkles } from "lucide-react";
import { sheetPrice, sheetReason, summarizeReceipts } from "./sheet-generation";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog, DialogBody, DialogClose, DialogContent, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import type { GenerationEstimate } from "@/types";
import { STUDIO_ASSET_TYPES } from "../studio-location";
import { useBatchReceipt } from "../useBatchReceipt";

function name(id: string) {
  return id.split("/").slice(1).join(" / ");
}

export function EpisodeSheets({ project, episode, estimate, label, onClose }: {
  project: string; episode: number | null; label: string; estimate: GenerationEstimate; onClose: () => void;
}) {
  const { t } = useTranslation(["assets", "common", "dashboard"]);
  const [count, setCount] = useState(1);
  const [open, setOpen] = useState(true);
  const [selected, setSelected] = useState(() => new Set(estimate.targets.map(row => row.unit_id)));
  const { busy, receipt, submit } = useBatchReceipt<Map<string, string>>(project, JSON.stringify([project, episode]));

  const { targets, skipped } = estimate;
  const picked = targets.filter((row) => selected.has(row.unit_id));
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
    void submit({ action: "asset", scope: "batch", episode_id: episode ?? undefined, unit_ids, ...(count > 1 ? { count } : {}) }, ({ generation_batch: batch }) => {
      const grouped = new Map<string, typeof batch.members>();
      for (const row of batch.members) {
        const list = grouped.get(row.unit_id) ?? [];
        list.push(row);
        grouped.set(row.unit_id, list);
      }
      const receipts = new Map(Array.from(grouped, ([unitId, members]) => [unitId, summarizeReceipts(members)]));
      for (const row of batch.skipped) if (!receipts.has(row.unit_id)) receipts.set(row.unit_id, sheetReason({ reason: "reuse" }));
      return receipts;
    }, (receipts) => {
      const [type, ...parts] = unit_ids[0].split("/");
      const asset = STUDIO_ASSET_TYPES.find((value) => value === type);
      const lines = picked.map(({ unit_id, shots }) =>
        [name(unit_id), ...(shots ?? []), receipts.get(unit_id) ?? t("sheet_not_submitted")].join(" · "));
      return {
        text: [`${t("sheet_receipt")} · ${label}`, ...lines].join("\n"),
        target: asset ? { kind: "asset", asset_type: asset, asset_id: parts.join("/") } : episode !== null ? { kind: "episode", episode_id: episode } : undefined,
      };
    }).then(ok => { if (ok) setCount(1); });
  };
  return (
    <Dialog open={open} onOpenChange={(next) => { if (!busy) setOpen(next); }}
      onOpenChangeComplete={(visible) => { if (!visible) onClose(); }}>
      <DialogContent className="max-w-xl">
        <DialogHeader>
          <DialogTitle>{t(receipt ? "sheet_receipt" : episode === null ? "sheet_fill_all" : "sheet_fill")} · {label}</DialogTitle>
        </DialogHeader>
        <DialogBody>
          {!receipt && targets.length > 0 && <div className="flex flex-wrap items-center gap-2">
            <CandidateCount count={count} change={setCount} disabled={busy} />
            <CandidateEstimate targets={picked.length} count={count} calls={picked.length * count}
              cost={picked.length ? sheetPrice(picked, count) : "–"} />
          </div>}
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
                      {receipt ? receipt.get(id) ?? t("sheet_not_submitted") : sheetPrice([row], count)}
                    </span>
                  </label>
                </li>
              );
            })}
          </ul>
          {!receipt && skipped.length > 0 && (
            <details open={!targets.length} className="mt-3 text-xs text-muted-foreground">
              <summary className="cursor-pointer">{t("sheet_batch_skipped", { count: skipped.length })}</summary>
              {skipped.map((row) => <p key={row.unit_id} className="mt-2 wrap-anywhere">
                {name(row.unit_id)} · {row.shots?.join(" · ")} · {sheetReason(row)}
              </p>)}
            </details>
          )}
        </DialogBody>
        <DialogFooter>
          <DialogClose render={<Button variant="outline" disabled={busy} />}>{t(receipt || !targets.length ? "common:close" : "common:cancel")}</DialogClose>
          {!receipt && targets.length > 0 &&
            <Button disabled={busy || !picked.length} onClick={generate} className="h-9 max-w-full">
              <Sparkles aria-hidden />{busy ? t("sheet_batch_submitting") : t("sheet_fill_selected", { count: picked.length })}
              {!!picked.length && <span className="truncate tabular-nums">· {sheetPrice(picked, count)}</span>}
            </Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
