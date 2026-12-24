import { useEffect, useState } from "react";
import { CheckCircle2, Globe, Monitor, Network } from "lucide-react";
import { Link } from "wouter";
import { useTranslation } from "react-i18next";
import { settingsSectionPath } from "@/app-routes";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { SettingCard, SettingRow } from "@/components/studio/system-settings/SettingRows";
import { Button, buttonVariants } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { probeErrors, type DesktopHost, type RemoteProbeResult, type SavedConnection } from "../../../desktop/src/shared/desktop-bridge";

export function DesktopConnections({ desktop, compact = false }: { desktop: DesktopHost; compact?: boolean }) {
  const { t } = useTranslation("dashboard");
  const confirmLeave = useConfirmLeave();
  const { connections, target } = desktop;
  const remote = desktop.mode === "remote";
  const [saved, setSaved] = useState<SavedConnection[]>([]);
  const [label, setLabel] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [tested, setTested] = useState<Extract<RemoteProbeResult, { ok: true }>>();
  const current = remote ? t("desktop_remote", { label: target.label }) : t("desktop_local");
  const others = saved.filter(c => c.id !== target.id);

  useEffect(() => {
    let live = true;
    void connections.list().then(list => { if (live) setSaved(list); })
      .catch(() => { if (live) setError(t("desktop_connection_error")); });
    return () => { live = false; };
  }, [connections, t]);

  useEffect(() => {
    if (!compact && window.location.hash === "#desktop-connections")
      document.getElementById("desktop-connections")?.scrollIntoView({ block: "nearest" });
  }, [compact]);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    setTested(undefined);
    try {
      await action();
    } catch (cause) {
      setError(failureMessage(cause));
    } finally {
      setBusy(false);
    }
  }

  function switchTo(connection?: Omit<SavedConnection, "id">) {
    confirmLeave(() => void run(() => connection ? connections.switchToRemote(connection) : connections.switchToLocal()));
  }

  function remove(id: string) {
    void run(async () => {
      await connections.remove(id);
      setSaved(await connections.list());
    });
  }

  function failureMessage(error: unknown) {
    const messages = {
      [probeErrors.invalid]: t("desktop_invalid"),
      [probeErrors.timeout]: t("desktop_timeout"),
      [probeErrors.server]: t("desktop_server"),
      [probeErrors.unreachable]: t("desktop_unreachable"),
    };
    // Electron prefixes rejected invocations with the IPC channel name.
    return Object.entries(messages).find(([cause]) => String(error).endsWith(cause))?.[1] ?? t("desktop_connection_error");
  }

  async function probe() {
    const result = await connections.probeRemote(baseUrl);
    if (result.ok) setTested(result);
    else setError(failureMessage(result.error));
  }

  const message = error && <p role="alert" className="text-sm text-destructive">{error}</p>;
  const Icon = remote ? Globe : Monitor;
  if (compact) return (
    <div className="flex min-w-0 flex-col gap-1 border-y py-2">
      <div className="mx-2 flex items-center gap-2 text-xs font-medium text-primary">
        <Icon aria-hidden className="size-4 shrink-0" /><span title={target.baseUrl ?? current} className="truncate">{current}</span>
      </div>
      <div className="flex max-h-44 flex-col overflow-y-auto [&>button]:shrink-0">
        {remote && <Button variant="ghost" className="justify-start" disabled={busy} onClick={() => switchTo()}>{t("desktop_back_local")}</Button>}
        {others.map(c => <Button key={c.id} variant="ghost" className="justify-start" title={c.baseUrl} disabled={busy} onClick={() => switchTo(c)}>
          <span className="truncate">{c.label}</span>
        </Button>)}
      </div>
      <Link href={settingsSectionPath("general") + "#desktop-connections"} className={buttonVariants({ variant: "ghost", className: "h-auto min-h-8 justify-start whitespace-normal text-left" })}>
        <Network aria-hidden />{t("desktop_manage")}
      </Link>
      {message}
    </div>
  );

  return (
    <SettingCard id="desktop-connections" title={t("desktop_connections")}>
      <SettingRow label={<span className="flex items-center gap-2 text-sm font-medium"><Icon aria-hidden className="size-4 shrink-0 text-primary" /><span className="break-all">{current}</span></span>}
        description={target.baseUrl && <span className="break-all">{target.baseUrl}</span>}>
        {remote && <div className="flex flex-wrap gap-2">
          <Button variant="outline" disabled={busy} onClick={() => switchTo()}>{t("desktop_back_local")}</Button>
          <Button variant="ghost" className="text-destructive" disabled={busy} onClick={() => remove(target.id)}>{t("desktop_remove")}</Button>
        </div>}
      </SettingRow>
      {others.map(c => (
        <SettingRow key={c.id} label={<span className="break-all text-sm font-medium">{c.label}</span>} description={<span className="break-all">{c.baseUrl}</span>}>
          <div className="flex gap-2">
            <Button variant="outline" disabled={busy} onClick={() => switchTo(c)}>{t("desktop_switch")}</Button>
            <Button variant="ghost" className="text-destructive" disabled={busy} onClick={() => remove(c.id)}>{t("desktop_remove")}</Button>
          </div>
        </SettingRow>
      ))}
      <form className="flex flex-col gap-4 p-4" onSubmit={event => { event.preventDefault(); switchTo({ label, baseUrl }); }}>
        <div className="grid gap-3 @md/page:grid-cols-[1fr_2fr]">
          <div className="grid gap-1.5">
            <label htmlFor="workspace-label" className="text-sm font-medium">{t("desktop_name")}</label>
            <Input id="workspace-label" value={label} disabled={busy} onChange={event => setLabel(event.target.value)} placeholder={t("desktop_name_hint")} />
          </div>
          <div className="grid gap-1.5">
            <label htmlFor="workspace-url" className="text-sm font-medium">{t("desktop_url")}</label>
            <Input id="workspace-url" inputMode="url" required placeholder="https://studio.example.com" disabled={busy} value={baseUrl}
              onChange={event => { setBaseUrl(event.target.value); setTested(undefined); setError(""); }} />
          </div>
        </div>
        {message}
        {tested?.legacyVersion && <p role="alert" className="text-sm text-warn">{t("desktop_legacy", { version: tested.legacyVersion })}</p>}
        <div className="flex flex-wrap items-center justify-end gap-2">
          {tested && <span role="status" className="mr-auto flex items-center gap-1.5 rounded-full bg-primary/10 px-2 py-1 text-sm text-foreground">
            <CheckCircle2 aria-hidden className="size-4 text-primary" />{t(tested.authEnabled === null ? "desktop_auth_unknown" : tested.authEnabled ? "desktop_auth_on" : "desktop_auth_off")}
          </span>}
          <Button type="button" variant="outline" disabled={busy || !baseUrl.trim()} onClick={() => void run(probe)}>{t("desktop_probe")}</Button>
          <Button type="submit" disabled={busy || !baseUrl.trim()}>{t("desktop_connect")}</Button>
        </div>
      </form>
    </SettingCard>
  );
}
