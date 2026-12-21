import { useEffect, useState, type ReactNode } from "react";
import { AlertTriangle } from "lucide-react";
import { useTranslation } from "react-i18next";
import { API, ApiRequestError } from "@/api";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { useAppStore } from "@/stores/app-store";
import { useAssistantStore } from "@/stores/assistant-store";
import type { MarketEntry } from "@/types";
import { errMsg } from "@/utils/async";
import { MarketEntryRating } from "./MarketEntryRating";
import { MarketInstallBadges } from "./MarketInstallBadges";

type Preview = Awaited<ReturnType<typeof API.previewMarketSkill>>;

export function MarketSkillDialog({
  entry, project, destination, loaded, official, onRated, onClose, onInstalled,
}: {
  entry: MarketEntry;
  project?: string;
  destination: (disabled: boolean) => ReactNode;
  loaded: boolean;
  official: boolean;
  onRated: () => void;
  onClose: () => void;
  onInstalled: () => void;
}) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [preview, setPreview] = useState<Preview>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const pushToast = useAppStore((state) => state.pushToast);
  const { source_id: sourceId, slug } = entry;
  const installed = loaded ? entry.installation : null;
  const updating = installed?.state === "update_available";

  useEffect(() => {
    const controller = new AbortController();
    API.previewMarketSkill(sourceId, slug, controller.signal).then(
      (data) => { if (!controller.signal.aborted) setPreview(data); },
      (err: unknown) => { if (!controller.signal.aborted) setError(errMsg(err)); },
    );
    return () => controller.abort();
  }, [sourceId, slug]);

  const install = async (confirmed: boolean) => {
    if (!preview || !loaded || busy) return;
    setBusy(true);
    setError("");
    try {
      await API.installMarketSkill(sourceId, slug, preview.digest, project, confirmed);
      useAssistantStore.setState((state) => ({ skillsRevision: state.skillsRevision + 1 }));
      pushToast(updating ? t("market_update_success", { version: preview.version }) : t("market_install_success"), "success");
      onInstalled();
    } catch (err) {
      if (err instanceof ApiRequestError && err.status === 409 && !confirmed &&
          (err.diagnostic as { confirm_overwrite?: boolean } | undefined)?.confirm_overwrite) {
        setConfirm(true);
      } else {
        setError(errMsg(err));
      }
    } finally {
      setBusy(false);
    }
  };

  return <>
    <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose(); }}>
      <DialogContent size="lg">
        <DialogHeader>
          <DialogTitle className="break-all">{entry.name}</DialogTitle>
          <DialogDescription>{entry.source_display_name} · {t("market_entry_byline", {
            author: entry.author, version: entry.version,
          })}</DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-4">
          <div className="flex flex-wrap items-center gap-3">
            {destination(busy)}
            {installed && <MarketInstallBadges state={installed.state} modified={installed.modified} />}
          </div>
          {!preview && !error && <p role="status">{t("common:loading")}</p>}
          {preview && <>
            {preview.has_scripts && <p className="flex items-start gap-2 rounded-lg bg-warn/10 p-3 text-warn">
              <AlertTriangle className="size-4 shrink-0" aria-hidden />{t("skills_risk")}
            </p>}
            <section className="space-y-2">
              <h3 className="font-medium">SKILL.md</h3>
              <pre className="max-h-64 overflow-auto rounded-lg bg-muted/50 p-3 text-xs break-words whitespace-pre-wrap">
                {preview.content}
              </pre>
            </section>
            <section className="space-y-2">
              <h3 className="font-medium">{t("market_skill_files")} · {preview.files.length}</h3>
              <ul className="max-h-36 divide-y overflow-auto rounded-lg border px-3 font-mono text-xs">
                {preview.files.map((file) => <li key={file.path} className="flex justify-between gap-2 py-2">
                  <span className="break-all">{file.path}</span>
                  <span className="shrink-0 text-muted-foreground" title={file.sha256}>SHA-256 {file.sha256.slice(0, 12)}…</span>
                </li>)}
              </ul>
            </section>
          </>}
          {official && <MarketEntryRating sourceId={sourceId} slug={slug} project={project}
            installed={!!installed} busy={busy} onBusyChange={setBusy} onRated={onRated} />}
          {error && <p role="alert" className="text-destructive">{error}</p>}
        </DialogBody>
        <DialogFooter>
          <Button variant="outline" disabled={busy} onClick={onClose}>{t("common:cancel")}</Button>
          <Button disabled={busy || !loaded || !preview || preview.version !== entry.version ||
            !entry.min_app_version_satisfied || installed?.state === "current"}
            onClick={() => updating ? setConfirm(true) : void install(false)}>
            {updating ? t("market_update_to", { version: entry.version }) :
              t(installed ? "market_installed" : "market_confirm_install")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
    <AlertDialog open={confirm} onOpenChange={setConfirm}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{entry.name}</AlertDialogTitle>
          <AlertDialogDescription>{t("market_skill_backup")}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>{t("common:cancel")}</AlertDialogCancel>
          <AlertDialogAction onClick={() => void install(true)}>{t("skills_confirm")}</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  </>;
}
