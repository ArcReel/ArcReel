import { DesktopConnections } from "@/desktop/DesktopConnections";
import { RevealFile } from "@/desktop/RevealFile";
import { DataDirectory, KeepAwake } from "@/desktop/DesktopSettings";
import { useDesktopHost } from "@/desktop/host";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { isThemePreference, setThemePreference, THEME_PREFERENCES, useThemePreference } from "@/theme";
import { useEffect, useId, useRef, useState } from "react";
import { Check, Download, Loader2, LogOut } from "lucide-react";
import { useTranslation } from "react-i18next";

import { API } from "@/api";
import { type SettingsSection } from "@/app-routes";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { studioProjectPath } from "@/components/studio/studio-location";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { LANGUAGE_DISPLAY_LABELS, SUPPORTED_LANGUAGES, type SupportedLanguage } from "@/i18n";
import { useAuthStore } from "@/stores/auth-store";
import { errMsg, isAbortError } from "@/utils/async";
import { SubnavPage, type SubnavItem } from "./SettingsSubnav";
import { downloadBlob } from "@/utils/download";
import { DeletedProjectsPanel } from "./DeletedProjectsPanel";
import { MediaStorageSection } from "./media-storage/MediaStorageSection";
import { SettingCard, SettingRow, SettingsPageHeader } from "./SettingRows";

const LANGUAGE_ITEMS = SUPPORTED_LANGUAGES.map((lang) => ({ value: lang, label: LANGUAGE_DISPLAY_LABELS[lang] }));

function isSupportedLanguage(value: unknown): value is SupportedLanguage {
  return SUPPORTED_LANGUAGES.includes(value as SupportedLanguage);
}

export function GeneralSettingsView() {
  const { t } = useTranslation("dashboard");
  const desktop = useDesktopHost();
  const theme = useThemePreference();
  return (
    <div className="flex flex-col gap-6">
      <SettingsPageHeader title={t("settings_nav_general")} />
      <SettingCard><LanguageRow /></SettingCard>
      <SettingCard title={t("settings_theme")}>
        <div className="p-3">
          <RadioGroup
            aria-label={t("settings_theme")}
            value={theme}
            onValueChange={(value) => {
              if (isThemePreference(value)) setThemePreference(value);
            }}
            className="grid-cols-1 gap-3 @md/page:grid-cols-3"
          >
            {THEME_PREFERENCES.map((value) => (
              // eslint-disable-next-line jsx-a11y/label-has-associated-control -- 内嵌的 Base UI RadioGroupItem 提供单选控件与表单输入。
              <label
                key={value}
                className="sg-card-interactive relative flex min-w-0 cursor-pointer flex-col gap-3 rounded-xl p-2 ring-1 ring-border hover:bg-muted/50 has-data-checked:ring-2 has-data-checked:ring-primary has-focus-visible:outline-2 has-focus-visible:outline-offset-4 has-focus-visible:outline-ring"
              >
                <RadioGroupItem value={value} className="absolute sr-only" />
                <ThemePreview theme={value} />
                <span className="flex min-w-0 flex-col gap-1 px-1 pb-1">
                  <span className="flex items-center justify-between gap-2 text-sm font-medium">
                    {t(`settings_theme_${value}`)}
                    {theme === value && (
                      <span aria-hidden className="grid size-5 shrink-0 place-items-center rounded-full bg-primary text-primary-foreground">
                        <Check className="size-3.5" />
                      </span>
                    )}
                  </span>
                  <span className="text-xs text-muted-foreground">{t(`settings_theme_${value}_hint`)}</span>
                </span>
              </label>
            ))}
          </RadioGroup>
        </div>
      </SettingCard>
      {desktop?.capabilities.keepAwake && <KeepAwake desktop={desktop} />}
      {desktop?.capabilities.remoteConnections && <DesktopConnections desktop={desktop} />}
      {desktop?.mode !== "local" && <SettingCard title={t("settings_login_title")}><LoginRow /></SettingCard>}
    </div>
  );
}

/** 系统模式在同一个窗口的中线切换两套配色。 */
function ThemePreview({ theme }: { theme: (typeof THEME_PREFERENCES)[number] }) {
  return (
    <svg aria-hidden viewBox="0 0 180 100" className="w-full rounded-lg">
      {(["light", "dark"] as const).map((mode) => {
        if (theme !== "system" && theme !== mode) return null;
        const dark = mode === "dark";
        const accent = dark ? "var(--sg-brand-dark)" : "var(--sg-brand-light)";
        const start = theme === "system" && dark ? 90 : 0;
        const width = theme === "system" ? 90 : 180;
        return (
          <svg key={mode} x={start} width={width} height="100" viewBox={`${start} 0 ${width} 100`} overflow="hidden">
            <rect width="180" height="100" fill={dark ? "#0c0d10" : "#e9ecef"} />
            <g fill={dark ? "#23262d" : "#fff"}>
              <rect x="7" y="7" width="40" height="86" rx="6" />
              <rect x="53" y="7" width="120" height="18" rx="6" />
              <rect x="53" y="31" width="120" height="62" rx="6" />
            </g>
            <rect x="13" y="24" width="28" height="7" rx="3" fill={accent} />
            <rect x="62" y="13" width="29" height="6" rx="3" fill={accent} />
            <circle cx="162" cy="16" r="4" fill={accent} />
            <g fill={dark ? "#414752" : "#d5d9de"}>
              <rect x="13" y="14" width="19" height="4" rx="2" />
              <rect x="13" y="37" width="24" height="4" rx="2" />
              <rect x="13" y="47" width="17" height="4" rx="2" />
              <rect x="62" y="40" width="43" height="5" rx="2" />
              <rect x="62" y="52" width="102" height="31" rx="4" />
            </g>
          </svg>
        );
      })}
    </svg>
  );
}

export function StorageSettingsView({ section }: { section: SettingsSection }) {
  const { t } = useTranslation("dashboard");
  const desktop = useDesktopHost();
  const items: SubnavItem[] = [
    { section: "media-storage", label: t("settings_media_storage"), tier: "constrained" },
    { section: "deleted-projects", label: t("settings_trash"), tier: "constrained" },
    { section: "diagnostics", label: t("settings_diagnostics"), tier: "constrained" },
  ];
  return (
    <SubnavPage label={t("settings_nav_storage")} items={items} active={section}>
      {desktop?.capabilities.localDataDir && section !== "deleted-projects" && <DataDirectory desktop={desktop} />}
      {section === "deleted-projects" ? <DeletedProjectsSection />
        : section === "diagnostics" ? (
          <div className="flex flex-col gap-3">
            <h2 className="text-xl font-semibold tracking-tight">{t("diagnostics_section_title")}</h2>
            <SettingCard><DiagnosticsRow /></SettingCard>
          </div>
        ) : <MediaStorageSection />}
    </SubnavPage>
  );
}

function LanguageRow() {
  const { t, i18n } = useTranslation("dashboard");
  const labelId = useId();
  const currentLanguage = i18n.language.split("-")[0];
  return (
    <SettingRow
      label={
        <span id={labelId} className="text-sm font-medium">
          {t("settings_interface_language")}
        </span>
      }
    >
      <Select
        items={LANGUAGE_ITEMS}
        value={isSupportedLanguage(currentLanguage) ? currentLanguage : null}
        onValueChange={(value) => {
          if (isSupportedLanguage(value)) void i18n.changeLanguage(value);
        }}
      >
        <SelectTrigger aria-labelledby={labelId} className="w-44">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {LANGUAGE_ITEMS.map((item) => (
            <SelectItem key={item.value} value={item.value}>
              {item.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </SettingRow>
  );
}

/** 登录：启用登录时显示当前账号并可登出；未启用时说明任何能访问本实例的人都可直接使用。 */
function LoginRow() {
  const { t } = useTranslation(["dashboard", "common"]);
  const username = useAuthStore((s) => s.username);
  const confirmLeave = useConfirmLeave();
  const logout = useAuthStore((s) => s.logout);
  const [enabled, setEnabled] = useState<boolean | null | "error">(null);

  useEffect(() => {
    const controller = new AbortController();
    API.getAuthStatus({ signal: controller.signal })
      .then((status) => {
        if (!controller.signal.aborted) setEnabled(status.enabled);
      })
      .catch((error: unknown) => {
        if (!isAbortError(error)) setEnabled("error");
      });
    return () => controller.abort();
  }, []);

  if (enabled === null || enabled === "error") {
    return <SettingRow label={enabled === null ? t("common:loading") : t("settings_login_load_failed")} />;
  }
  if (enabled === false) {
    return <SettingRow label={<span className="text-sm font-medium">{t("settings_login_disabled")}</span>} description={t("settings_login_disabled_desc")} />;
  }
  return (
    <SettingRow
      label={<span className="text-sm font-medium">{username ? t("settings_login_signed_in_as", { name: username }) : t("settings_login_signed_in")}</span>}
      description={t("settings_login_desc")}
    >
      <Button variant="outline" onClick={() => confirmLeave(logout)}>
        <LogOut aria-hidden data-icon="inline-start" />
        {t("common:logout")}
      </Button>
    </SettingRow>
  );
}

function DiagnosticsRow() {
  const { t } = useTranslation("dashboard");
  const desktop = useDesktopHost();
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

function DeletedProjectsSection() {
  const { t } = useTranslation("dashboard");
  const headingId = useId();
  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-3">
      <h2 id={headingId} className="text-xl font-semibold tracking-tight">
        {t("lobby_deleted_projects")}
      </h2>
      <DeletedProjectsPanel openHref={studioProjectPath} />
    </section>
  );
}
