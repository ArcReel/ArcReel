import { Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";

import { AlertDialogAction, AlertDialogCancel, AlertDialogFooter } from "@/components/ui/alert-dialog";

export function DeleteDialogFooter({ submitting, onDelete }: { submitting: boolean; onDelete: () => Promise<void> }) {
  const { t } = useTranslation("common");
  return (
    <AlertDialogFooter>
      <AlertDialogCancel disabled={submitting}>{t("cancel")}</AlertDialogCancel>
      <AlertDialogAction variant="destructive" disabled={submitting} onClick={() => void onDelete()}>
        {submitting && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
        {t("delete")}
      </AlertDialogAction>
    </AlertDialogFooter>
  );
}
