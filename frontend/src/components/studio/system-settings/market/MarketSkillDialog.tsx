import { useEffect, useState, type ReactNode } from "react";
import { SkillFileExplorer } from "../../shared/skills/SkillFileExplorer";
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
import { EntryIcon, SkillCommand } from "./MarketEntryCard";
import { MarketEntryRating } from "./MarketEntryRating";
import { MarketInstallBadges } from "./MarketInstallBadges";

type Preview = Awaited<ReturnType<typeof API.previewMarketSkill>>;

export function MarketSkillDialog({
  entry, project, myRating, destination, loaded, official, onRated, onClose, onInstalled,
}: {
  entry: MarketEntry;
  project?: string;
  myRating?: number | null;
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
          <div className="flex items-start gap-3">
            <EntryIcon entry={preview?.icon && !entry.icon_name ? { ...entry, icon_name: preview.icon } : entry} />
            <div className="min-w-0 space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <DialogTitle className="text-[15px] leading-snug font-semibold tracking-tight wrap-anywhere">{entry.title || entry.name}</DialogTitle>
                <SkillCommand entry={entry} />
              </div>
              <DialogDescription className="text-xs">{entry.source_display_name} · {t("market_entry_byline", {
                author: entry.author, version: entry.version,
              })}</DialogDescription>
            </div>
          </div>
          {entry.description && <p className="text-[13px] leading-relaxed wrap-anywhere text-muted-foreground">{entry.description}</p>}
        </DialogHeader>
        <DialogBody className="space-y-4">
          <div className="flex flex-wrap items-center gap-3">
            {destination(busy)}
            {installed && <MarketInstallBadges state={installed.state} modified={installed.modified} />}
          </div>
          {!preview && !error && <p role="status">{t("common:loading")}</p>}
          {preview && <SkillFileExplorer skill={preview} />}
          {official && <MarketEntryRating sourceId={sourceId} slug={slug} project={project}
            myRating={myRating} installed={!!(installed || entry.installed_anywhere || preview?.installed_anywhere)} busy={busy} onBusyChange={setBusy} onRated={onRated} />}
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
          <AlertDialogTitle>{entry.title || entry.name}</AlertDialogTitle>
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
