import { useState } from "react";
import { Loader2 } from "lucide-react";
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
import type { SessionMeta } from "@/types";
import { sessionTitle } from "./model/session-title";

export function StudioDeleteSessionDialog({
  session,
  onDelete,
  onClose,
}: {
  session: SessionMeta | null;
  onDelete: (sessionId: string) => Promise<boolean>;
  onClose: () => void;
}) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [shown, setShown] = useState(session);
  if (session !== null && session !== shown) setShown(session);
  const [deleting, setDeleting] = useState(false);
  const [failed, setFailed] = useState(false);

  const close = () => {
    setFailed(false);
    onClose();
  };

  const confirm = async () => {
    if (!session || deleting) return;
    setDeleting(true);
    setFailed(false);
    let deleted: boolean;
    try {
      deleted = await onDelete(session.id);
    } finally {
      setDeleting(false);
    }
    if (!deleted) {
      setFailed(true);
      return;
    }
    close();
  };

  const title = sessionTitle(shown ?? undefined, t);

  return (
    <AlertDialog
      open={session !== null}
      onOpenChange={(open) => {
        if (!open && !deleting) close();
      }}
    >
      <AlertDialogContent size="sm" className="surface-raised rounded-2xl">
        <AlertDialogHeader>
          <AlertDialogTitle>{t("dashboard:delete_session_title", { title })}</AlertDialogTitle>
          <AlertDialogDescription>{t("dashboard:delete_session_desc")}</AlertDialogDescription>
        </AlertDialogHeader>
        {failed && (
          <AlertDialogBody tabIndex={0} role="region" aria-label={t("dashboard:delete_session_title", { title })}>
            <p role="alert" className="text-destructive">
              {t("dashboard:delete_session_failed")}
            </p>
          </AlertDialogBody>
        )}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={deleting}>{t("common:cancel")}</AlertDialogCancel>
          <AlertDialogAction variant="destructive" disabled={deleting} onClick={() => void confirm()}>
            {deleting && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
            {t("dashboard:delete_session")}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
