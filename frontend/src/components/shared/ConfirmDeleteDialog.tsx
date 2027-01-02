import { useState, type ReactNode } from "react";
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
import { errMsg } from "@/utils/async";

export interface ConfirmDeleteDialogProps {
  open: boolean;
  title: string;
  description: ReactNode;
  children?: ReactNode;
  confirmLabel?: string;
  pendingLabel?: string;
  confirmDisabled?: boolean;
  pending?: boolean;
  formatError?: (err: unknown) => string;
  onClose: () => void;
  onConfirm: () => Promise<void>;
}

/** Keeps the last non-null value so dialog copy stays stable during close animations. */
export function useRetainedValue<T>(value: T | null): T | null {
  const [retained, setRetained] = useState(value);
  if (value !== null && value !== retained) {
    setRetained(value);
  }
  return value ?? retained;
}

export function ConfirmDeleteDialog({
  open,
  title,
  description,
  children,
  confirmLabel,
  pendingLabel,
  confirmDisabled = false,
  pending = false,
  formatError,
  onClose,
  onConfirm,
}: ConfirmDeleteDialogProps) {
  const { t } = useTranslation("common");
  const [internalPending, setInternalPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [wasOpen, setWasOpen] = useState(open);

  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) setError(null);
  }

  const busy = pending || internalPending;
  const actionLabel = confirmLabel ?? t("delete");

  const handleConfirm = async () => {
    if (!open || busy || confirmDisabled) return;
    setInternalPending(true);
    setError(null);
    try {
      await onConfirm();
    } catch (err) {
      setError(formatError ? formatError(err) : errMsg(err));
    } finally {
      setInternalPending(false);
    }
  };

  return (
    <AlertDialog
      open={open}
      onOpenChange={(next) => {
        if (!next && !busy) {
          setError(null);
          onClose();
        }
      }}
    >
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
        </AlertDialogHeader>
        <AlertDialogBody tabIndex={0} role="region" aria-label={title}>
          <div className="flex flex-col gap-3">
            <AlertDialogDescription>{description}</AlertDialogDescription>
            {children}
            {error && (
              <p role="alert" className="text-sm wrap-break-word text-destructive">
                {error}
              </p>
            )}
          </div>
        </AlertDialogBody>
        <AlertDialogFooter>
          <AlertDialogCancel disabled={busy}>{t("cancel")}</AlertDialogCancel>
          <AlertDialogAction variant="destructive" disabled={!open || busy || confirmDisabled} onClick={() => void handleConfirm()}>
            {busy && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
            {busy && pendingLabel ? pendingLabel : actionLabel}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
