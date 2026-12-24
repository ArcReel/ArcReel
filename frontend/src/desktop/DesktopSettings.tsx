import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { SettingCard, SettingRow } from "@/components/studio/system-settings/SettingRows";
import { errMsg } from "@/utils/async";
import { useDesktopUpdateState, type getDesktopHost } from "./host";

type Host = NonNullable<ReturnType<typeof getDesktopHost>>;
type Props = { desktop: Host };

export function KeepAwake({ desktop }: Props) {
  const { t } = useTranslation("dashboard");
  const [enabled, setEnabled] = useState<boolean>();
  const [error, setError] = useState("");
  useEffect(() => {
    void desktop.settings.getKeepAwakeEnabled().then(setEnabled).catch(e => setError(errMsg(e)));
  }, [desktop]);
  return (
    <SettingCard>
      <SettingRow label={t("desktop_awake")} description={error ? <p role="alert">{error}</p> : t("desktop_awake_hint")}>
        <Switch checked={enabled ?? true} disabled={enabled === undefined} aria-label={t("desktop_awake")}
          onCheckedChange={value => {
            setError("");
            void desktop.settings.setKeepAwakeEnabled(value).then(() => setEnabled(value)).catch(e => setError(errMsg(e)));
          }} />
      </SettingRow>
    </SettingCard>
  );
}

export function DataDirectory({ desktop }: Props) {
  const { t, i18n } = useTranslation("dashboard");
  const [info, setInfo] = useState<Awaited<ReturnType<Host["fs"]["getDataDirInfo"]>>>();
  const [next, setNext] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    void desktop.fs.getDataDirInfo().then(setInfo).catch(e => setError(errMsg(e)));
  }, [desktop]);

  async function change() {
    if (!next || busy) return;
    setBusy(true);
    try {
      const result = await desktop.fs.changeDataDir(next);
      if (!result.ok) setError(result.error === "busy" ? t("desktop_busy") : result.error || t("desktop_folder_error"));
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
      setNext(null);
    }
  }

  return (
    <SettingCard title={t("desktop_data")} className="mb-6">
      {info && <SettingRow label={<span className="break-all text-sm">{info.path}</span>}
        description={info.freeBytes !== null && t("desktop_free", {
          size: (info.freeBytes / 1024 ** 3).toLocaleString(i18n.language, { maximumFractionDigits: 1 }),
        })}>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" onClick={() => void desktop.fs.openPath(info.path).then(ok => {
            if (!ok) setError(t("desktop_folder_error"));
          })}>{t("desktop_open")}</Button>
          <Button variant="outline" disabled={busy || info.overriddenByEnv} onClick={() => {
            setError("");
            void desktop.fs.pickDirectory({ defaultPath: info.path }).then(path => {
              if (path !== info.path) setNext(path);
            }).catch(e => setError(errMsg(e)));
          }}>{t("desktop_change")}</Button>
        </div>
      </SettingRow>}
      {info?.overriddenByEnv && <p className="p-4 text-sm">{t("desktop_data_env")}</p>}
      {info?.isOneDrive && <p role="alert" className="bg-warn/10 p-4 text-sm">{t("desktop_onedrive")}</p>}
      {error && <p role="alert" className="p-4 text-sm text-destructive">{error}</p>}
      <AlertDialog open={!!next} onOpenChange={open => { if (!open && !busy) setNext(null); }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("desktop_change")}</AlertDialogTitle>
            <AlertDialogDescription className="break-all">{t("desktop_change_hint", { path: next })}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={busy}>{t("common:cancel")}</AlertDialogCancel>
            <AlertDialogAction disabled={busy} onClick={() => void change()}>{t("desktop_change")}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </SettingCard>
  );
}

export function DesktopVersions({ desktop }: Props) {
  const { t } = useTranslation("dashboard");
  const state = useDesktopUpdateState();
  const [versions, setVersions] = useState<Awaited<ReturnType<Host["app"]["getVersions"]>>>();
  const [notice, setNotice] = useState("");
  useEffect(() => {
    void desktop.app.getVersions().then(setVersions).catch(e => setNotice(errMsg(e)));
  }, [desktop]);
  return (
    <section className="surface-raised flex flex-col gap-3 p-4 text-sm ring-1 ring-border/60">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <h3 className="text-lg font-semibold">{t("desktop_release", { version: versions?.releaseVersion ?? "—" })}</h3>
            <Badge variant="secondary">Beta</Badge>
          </div>
          <p className="text-muted-foreground">{t("desktop_engine", { version: versions?.engineVersion ?? "—" })}</p>
        </div>
        {state.status === "ready" ? (
          <Button onClick={() => void desktop.app.restartToUpdate().then(result => {
            setNotice(result.blockedByActiveTasks ? t("desktop_busy") : "");
          }).catch(e => setNotice(errMsg(e)))}>{t("desktop_restart")}</Button>
        ) : (
          <Button variant="outline" disabled={state.status !== "idle" && state.status !== "error"}
            onClick={() => void desktop.app.checkForUpdates()}>
            {t(state.status === "checking" ? "about_checking_update" : "about_check_update")}
          </Button>
        )}
      </div>
      {state.status === "unavailable" && <p>{t("desktop_unavailable")}</p>}
      {state.status === "idle" && <p>{t("about_up_to_date")}</p>}
      {"version" in state && <p role="status">{t(state.status === "ready" ? "desktop_ready" : "about_update_available")} · {state.version}</p>}
      {state.status === "downloading" && <div className="flex items-center gap-3">
        <progress className="flex-1" aria-label={t("desktop_downloading")} value={state.progress} max={100} />
        {state.progress}%
      </div>}
      {"releaseNotes" in state && state.releaseNotes && <div className="border-t pt-3">
        <h3 className="mb-2 font-medium">{t("about_release_notes")}</h3>
        <p className="whitespace-pre-wrap break-words">{state.releaseNotes}</p>
      </div>}
      {state.status === "error" && <p role="alert">{state.error}</p>}
      {notice && <p role="alert">{notice}</p>}
    </section>
  );
}
