import { useState } from "react";
import { Play, Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  AlertDialog, AlertDialogAction, AlertDialogBody, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import type { ProviderModelItem } from "@/types";

export type BatchAction = "enable" | "disable" | "delete";

interface Props {
  visible: ProviderModelItem[];
  selected: ProviderModelItem[];
  disabled: boolean;
  onSelect: (ids: Set<string>) => void;
  onApply: (action: BatchAction, targets: ProviderModelItem[]) => void;
  onTest: () => void;
}

export function ModelBatchBar({ visible, selected, disabled, onSelect, onApply, onTest }: Props) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [confirming, setConfirming] = useState(false);
  const ids = new Set(selected.map((m) => m.model_id));
  const selectable = visible.filter((m) => m.min_app_version_satisfied);
  const checked = selectable.filter((m) => ids.has(m.model_id)).length;
  const all = checked > 0 && checked === selectable.length;
  const mixed = checked > 0 && !all;
  const hidden = selected.length - checked;
  const deletable = selected.filter((m) => !m.official);
  const enable = selected.filter((m) => !m.enabled);
  const disable = selected.filter((m) => m.enabled);
  return (
    <div className="surface-well flex min-h-11 flex-wrap items-center gap-x-3 gap-y-1 py-1.5 pr-2 pl-3.5">
      <label className="flex items-center gap-2.5 text-xs font-medium tabular-nums">
        <Checkbox
          aria-label={t("pm_select_visible")}
          checked={all}
          indeterminate={mixed}
          className={mixed ? "border-primary bg-primary text-primary-foreground before:h-0.5 before:w-2.5 before:bg-current [&_svg]:hidden" : undefined}
          disabled={disabled || selectable.length === 0}
          onCheckedChange={(next) => {
            const updated = new Set(ids);
            for (const { model_id } of selectable) {
              if (next) updated.add(model_id);
              else updated.delete(model_id);
            }
            onSelect(updated);
          }}
        />
        {t("pm_select_visible")} · {checked}/{selectable.length}
      </label>
      {hidden > 0 && <span className="text-xs text-muted-foreground">{t("pm_test_hidden_selected", { count: hidden })}</span>}
      {selected.length > 0 && (
        <div className="ml-auto flex flex-wrap items-center justify-end gap-1">
          <Button size="sm" variant="ghost" disabled={disabled} onClick={() => onSelect(new Set())}>
            {t("pm_test_clear_selection")}
          </Button>
          <Button size="sm" variant="outline" disabled={disabled || !enable.length} onClick={() => onApply("enable", enable)}>
            {t("pm_batch_enable")}
          </Button>
          <Button size="sm" variant="outline" disabled={disabled || !disable.length} onClick={() => onApply("disable", disable)}>
            {t("pm_batch_disable")}
          </Button>
          <Button size="sm" variant="outline" className="text-destructive" title={t("pm_batch_protected")}
            disabled={disabled || !deletable.length} onClick={() => setConfirming(true)}>
            <Trash2 aria-hidden data-icon="inline-start" />{t("pm_batch_delete", { count: deletable.length })}
          </Button>
          <Button size="sm" disabled={disabled} onClick={onTest}>
            <Play aria-hidden data-icon="inline-start" />{t("pm_test_selected", { count: selected.length })}
          </Button>
        </div>
      )}
      <AlertDialog open={confirming} onOpenChange={setConfirming}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("pm_batch_delete", { count: deletable.length })}</AlertDialogTitle>
          </AlertDialogHeader>
          <AlertDialogBody>
            <AlertDialogDescription>{t("pm_batch_delete_warning")}</AlertDialogDescription>
            <ul className="mt-3 text-sm wrap-anywhere">
              {deletable.map((m) => <li key={m.model_id}>{m.model_id}</li>)}
            </ul>
          </AlertDialogBody>
          <AlertDialogFooter>
            <AlertDialogCancel onClick={() => setConfirming(false)}>{t("common:cancel")}</AlertDialogCancel>
            <AlertDialogAction variant="destructive" disabled={disabled || !deletable.length} onClick={() => {
              setConfirming(false);
              onApply("delete", deletable);
            }}>{t("common:delete")}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
