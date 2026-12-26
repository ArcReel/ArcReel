import { MODEL_MEDIA_TYPES as MEDIA_ORDER } from "@/types/providers/custom-provider";
import { useTranslation } from "react-i18next";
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
import type { ProviderModelItem } from "@/types";
import { MEDIA_LABEL_KEY } from "./providerModelDisplay";

interface Props {
  targets: readonly ProviderModelItem[] | null;
  hasUnsavedChanges?: boolean;
  onCancel: () => void;
  onConfirm: (targets: readonly ProviderModelItem[]) => void;
}

export function ModelTestConfirmDialog({ targets, hasUnsavedChanges = false, onCancel, onConfirm }: Props) {
  const { t } = useTranslation(["dashboard", "common"]);
  const list = targets ?? [];
  const breakdown = MEDIA_ORDER.map((media) => ({
    media,
    count: list.filter((m) => m.media_type === media).length,
  })).filter((entry) => entry.count > 0);
  const title = t("pm_test_confirm_title");

  return (
    <AlertDialog
      open={targets !== null && targets.length > 0}
      onOpenChange={(open) => {
        if (!open) onCancel();
      }}
    >
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
        </AlertDialogHeader>
        <AlertDialogBody tabIndex={0} role="region" aria-label={title}>
          <div className="flex flex-col gap-3 text-sm">
            <AlertDialogDescription>
              {t(list.some((model) => model.media_type === "decision") ? "pm_test_confirm_decision" : "pm_test_confirm_description", { count: list.length })}
            </AlertDialogDescription>
            {breakdown.length > 0 && (
              <div className="rounded-md border border-border bg-muted/40 px-3 py-2">
                <p className="text-xs font-medium text-muted-foreground">
                  {t("pm_test_confirm_breakdown_heading", { count: list.length })}
                </p>
                <ul className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1 text-xs text-foreground">
                  {breakdown.map(({ media, count }) => (
                    <li key={media} className="tabular-nums">
                      {t("pm_test_confirm_modality_item", {
                        modality: t(MEDIA_LABEL_KEY[media]),
                        count,
                      })}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            <p className="text-xs text-muted-foreground">{t("pm_test_confirm_billing_note")}</p>
            {hasUnsavedChanges && (
              <p className="text-xs text-warn">{t("pm_sheet_test_unsaved_notice")}</p>
            )}
          </div>
        </AlertDialogBody>
        <AlertDialogFooter>
          <AlertDialogCancel onClick={onCancel}>{t("common:cancel")}</AlertDialogCancel>
          <AlertDialogAction onClick={() => onConfirm(list)}>
            {t("pm_test_confirm_action")}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
