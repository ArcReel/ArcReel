import { useState } from "react";
import { useTranslation } from "react-i18next";
import type { API } from "@/api";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { errMsg } from "@/utils/async";

type SyncResult = Awaited<ReturnType<typeof API.syncProviderModels>>;

interface Props {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  providerName: string;
  sync: () => Promise<SyncResult>;
}

export function FetchModelsDialog({ open, onOpenChange, ...props }: Props) {
  const [pending, setPending] = useState(false);
  return (
    <Dialog open={open} onOpenChange={(next) => { if (!pending) onOpenChange(next); }}>
      <DialogContent showCloseButton={false}>
        {open && <SyncBody {...props} pending={pending} setPending={setPending} close={() => onOpenChange(false)} />}
      </DialogContent>
    </Dialog>
  );
}

function SyncBody({ providerName, sync, close, pending, setPending }: Pick<Props, "providerName" | "sync"> & {
  close: () => void;
  pending: boolean;
  setPending: (value: boolean) => void;
}) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [error, setError] = useState<string>();
  const [result, setResult] = useState<SyncResult>();
  const run = async () => {
    setPending(true);
    setError(undefined);
    try {
      setResult(await sync());
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setPending(false);
    }
  };
  return <>
    <DialogHeader>
      <DialogTitle>{t("pm_fetch_title", { name: providerName })}</DialogTitle>
      <DialogDescription>{t("pm_fetch_description")}</DialogDescription>
    </DialogHeader>
    <DialogBody className="space-y-2 text-sm">
      {error ? <p role="alert" className="wrap-anywhere text-destructive">{error}</p> : (
        <p role="status" aria-busy={pending} className="surface-well px-3 py-2 font-medium tabular-nums">
          {pending ? t("common:loading") : t("pm_sync_result", result ?? { added: "—", updated: "—", removed: "—" })}
        </p>
      )}
      {result && <>
        {result.warnings.map((warning) => <p key={warning} className="text-warn">{warning}</p>)}
        {result.skipped.length > 0 && <details>
          <summary>{t("pm_sync_skipped", { count: result.skipped.length })}</summary>
          <p className="text-xs wrap-anywhere text-muted-foreground">{result.skipped.join(", ")}</p>
        </details>}
      </>}
    </DialogBody>
    <DialogFooter>
      <Button variant="outline" onClick={close} disabled={pending}>{t(result ? "common:close" : "common:cancel")}</Button>
      {!result && <Button onClick={() => void run()} disabled={pending}>
        {t(error ? "common:retry" : "pm_fetch_models")}
      </Button>}
    </DialogFooter>
  </>;
}
