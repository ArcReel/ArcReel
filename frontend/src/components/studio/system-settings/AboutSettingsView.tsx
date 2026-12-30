import { externalLinkClick } from "@/actions/external-link";
import { DesktopVersions } from "@/desktop/DesktopSettings";
import { RevealFile } from "@/desktop/RevealFile";
import { getDesktopHost } from "@/desktop/host";
import { downloadBlob } from "@/utils/download";
import { errMsg } from "@/utils/async";
import { SettingCard, SettingRow } from "./SettingRows";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { AlertTriangle, Download, ChevronRight, ExternalLink, Loader2, Play, RefreshCcw } from "lucide-react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { BRAND, getDocsUrl } from "@/branding";
import { StreamMarkdown } from "@/components/studio/agent/model/StreamMarkdown";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { formatDate } from "@/utils/date-format";
import { useOnboardingStore } from "@/stores/onboarding-store";
import type { GetSystemVersionResponse } from "@/types";

const ABOUT_DATE_OPTS: Intl.DateTimeFormatOptions = {
  year: "numeric",
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
};

export function AboutSettingsView() {
  const { t, i18n } = useTranslation(["dashboard", "common", "onboarding"]);
  const desktop = getDesktopHost();
  const startTour = useOnboardingStore((s) => s.start);
  const [data, setData] = useState<GetSystemVersionResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const versionLabelId = useId();

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const fetchVersion = useCallback(async () => {
    setError(null);
    setRefreshing(true);
    try {
      const result = await API.getSystemVersion();
      if (mountedRef.current) setData(result);
    } catch (err) {
      if (mountedRef.current) {
        setError(err instanceof Error ? err.message : t("about_load_failed"));
      }
    } finally {
      if (mountedRef.current) {
        setLoading(false);
        setRefreshing(false);
      }
    }
  }, [t]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- mount 后异步拉取版本，回调内回写状态
    if (!desktop?.capabilities.appUpdater) void fetchVersion();
  }, [desktop, fetchVersion]);

  const latest = data?.latest ?? null;
  const checkError = error ?? data?.update_check_error;

  return (
    <div className="flex flex-col gap-6">
      <header className="flex items-center gap-3">
        <img src="/logo-light.svg" alt="" className="size-12 dark:hidden" />
        <img src="/logo.svg" alt="" className="hidden size-12 dark:block" />
        <div>
          <h2 className="text-sm text-muted-foreground">{t("about")}</h2>
          <p className="text-2xl font-semibold tracking-tight">{BRAND.name}</p>
        </div>
      </header>

      {desktop?.capabilities.appUpdater ? <DesktopVersions desktop={desktop} /> : <section aria-labelledby={versionLabelId} className="flex flex-col surface-raised ring-1 ring-border/60">
        <div className="flex flex-wrap items-start justify-between gap-4 p-4">
          <div className="flex min-w-0 flex-col gap-2">
            <p id={versionLabelId} className="text-xs font-medium text-muted-foreground">
              {t("about_current_version")}
            </p>
            <div className="flex flex-wrap items-center gap-3">
              {loading ? (
                <span role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
                  <Loader2 className="size-4 animate-spin text-primary" aria-hidden />
                  {t("about_loading")}
                </span>
              ) : <span className="text-2xl font-medium tabular-nums">{data?.current.version ?? "—"}</span>}
              {data?.has_update ? (
                <Badge>{t("about_update_available")}</Badge>
              ) : data && !checkError && (
                <Badge variant="secondary">{t("about_up_to_date")}</Badge>
              )}
            </div>
            <div className="flex flex-col gap-0.5 text-sm text-muted-foreground">
              {latest && <p>{t("about_latest_version", { version: latest.version })}</p>}
              {latest?.published_at && (
                <p>
                  {t("about_published_at", {
                    date: formatDate(latest.published_at, i18n.language, ABOUT_DATE_OPTS, "-"),
                  })}
                </p>
              )}
              <p>
                {t("about_checked_at", {
                  date: formatDate(data?.checked_at ?? "", i18n.language, ABOUT_DATE_OPTS, "-"),
                })}
              </p>
            </div>
          </div>
          <Button variant="outline" onClick={() => void fetchVersion()} disabled={refreshing}>
            <RefreshCcw className={refreshing ? "animate-spin" : undefined} aria-hidden />
            {refreshing ? t("about_checking_update") : t("about_check_update")}
          </Button>
        </div>

        {checkError && (
          <p role="alert" className="mx-4 mb-4 flex items-start gap-2 rounded-md bg-warn/10 px-3 py-2 text-sm text-warn">
            <AlertTriangle aria-hidden className="mt-0.5 size-4 shrink-0" />
            <span className="min-w-0 break-words">{checkError}</span>
          </p>
        )}

        <div className="border-t border-border px-4 py-3">
          <Collapsible>
            <CollapsibleTrigger render={<Button variant="ghost" size="sm" className="-ml-2.5" />}>
              <ChevronRight aria-hidden className="transition-transform group-aria-expanded/button:rotate-90" />
              {t("about_release_notes")}
              {latest && <span className="font-normal text-muted-foreground tabular-nums">{latest.version}</span>}
            </CollapsibleTrigger>
            <CollapsibleContent className="mt-2">
              <div className="flex flex-col gap-3 pl-6">
                {latest?.body ? (
                  <div className="max-w-prose min-w-0 text-subtle-foreground">
                    <StreamMarkdown content={latest.body} />
                  </div>
                ) : (
                  <p className="text-sm text-muted-foreground">{t("about_release_notes_empty")}</p>
                )}
                {latest?.html_url && (
                  <a
                    href={latest.html_url} onClick={externalLinkClick("community")}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex w-fit items-center gap-1.5 text-sm text-primary underline-offset-4 hover:underline"
                  >
                    {t("about_open_release")}
                    <ExternalLink className="size-3.5" aria-hidden />
                  </a>
                )}
              </div>
            </CollapsibleContent>
          </Collapsible>
        </div>
      </section>}

      <section className="flex flex-col gap-3">
        <h3 className="text-base font-semibold">{t("diagnostics_section_title")}</h3>
        <SettingCard><DiagnosticsRow /></SettingCard>
      </section>

      <section className="flex flex-col items-start gap-2 surface-raised ring-1 ring-border/60 p-4">
        <h3 className="text-sm font-medium">{t("common:documentation")}</h3>
        <a
          href={getDocsUrl(i18n.language)} onClick={externalLinkClick("docs")}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex w-fit items-center gap-1.5 text-sm text-primary underline-offset-4 hover:underline"
        >
          {t("about_open_docs")}
          <ExternalLink className="size-3.5" aria-hidden />
        </a>
      </section>

      <section className="flex flex-col items-start gap-3 surface-raised ring-1 ring-border/60 p-4">
        <div className="flex flex-col gap-1">
          <h3 className="text-sm font-medium">{t("onboarding:replay_title")}</h3>
          <p className="text-sm text-muted-foreground">{t("onboarding:replay_desc")}</p>
        </div>
        <Button variant="outline" onClick={startTour}>
          <Play aria-hidden data-icon="inline-start" />
          {t("onboarding:replay_action")}
        </Button>
      </section>

      <section className="flex flex-col gap-2 surface-raised ring-1 ring-border/60 p-4">
        <h3 className="text-sm font-medium">{t("about_legal_title")}</h3>
        <div className="flex flex-col gap-1 text-sm text-muted-foreground">
          <a href="https://github.com/ArcReel/ArcReel/blob/main/LICENSE" onClick={externalLinkClick("docs")} target="_blank" rel="noreferrer"
            className="w-fit text-primary underline-offset-4 hover:underline">GNU AGPL v3</a>
          <p>Copyright © 2026 Pollo3470 and ArcReel contributors</p>
          <p>
            Powered by ArcReel —{" "}
            <a
              href="https://github.com/ArcReel/ArcReel" onClick={externalLinkClick("community")}
              target="_blank"
              rel="noreferrer"
              className="break-all text-primary underline-offset-4 hover:underline"
            >
              https://github.com/ArcReel/ArcReel
            </a>
          </p>
        </div>
      </section>
    </div>
  );
}

function DiagnosticsRow() {
  const { t } = useTranslation("dashboard");
  const desktop = getDesktopHost();
  const [saved, setSaved] = useState<string | null>(null);
  const [downloading, setDownloading] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const download = async () => {
    setDownloading(true);
    setDownloadError(null);
    try {
      if (desktop?.capabilities.localDiagnostics) {
        const result = await desktop.diagnostics.exportBundle();
        setSaved(result.savedPath);
        if (result.error) setDownloadError(result.error);
        return;
      }
      const { blob, filename } = await API.downloadDiagnostics();
      downloadBlob(blob, filename);
    } catch (err) {
      if (mountedRef.current) setDownloadError(errMsg(err));
    } finally {
      if (mountedRef.current) setDownloading(false);
    }
  };

  return (
    <SettingRow
      label={<span className="text-sm">{t("diagnostics_section_desc")}</span>}
      description={
        downloadError && (
          <p role="alert" className="text-destructive">
            {t("diagnostics_download_failed", { error: downloadError })}
          </p>
        )
      }
    >
      {desktop?.capabilities.localDiagnostics && (
        <Button className="mr-2" variant="outline" onClick={() => void desktop.diagnostics.openLogsDir()}>{t("desktop_logs")}</Button>
      )}
      <Button variant="outline" onClick={() => void download()} disabled={downloading}>
        {downloading ? <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" /> : <Download aria-hidden data-icon="inline-start" />}
        {downloading ? t("diagnostics_downloading") : t(desktop?.capabilities.localDiagnostics ? "desktop_bundle" : "diagnostics_download")}
      </Button>
      {desktop && saved && <RevealFile desktop={desktop} path={saved} />}
    </SettingRow>
  );
}
