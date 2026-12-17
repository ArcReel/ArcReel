import { useEffect, useId, useRef, useState } from "react";
import { ChevronRight, Download, Loader2, LogOut } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link, useSearch } from "wouter";

import { API } from "@/api";
import { settingsSectionPath, type SettingsSection } from "@/app-routes";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { studioProjectPath } from "@/components/studio/studio-location";
import { Button, buttonVariants } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { LANGUAGE_DISPLAY_LABELS, SUPPORTED_LANGUAGES, type SupportedLanguage } from "@/i18n";
import { useAuthStore } from "@/stores/auth-store";
import { errMsg, isAbortError } from "@/utils/async";
import { scrollIntoViewUntilSettled } from "@/utils/scroll-into-view";
import { downloadBlob } from "@/utils/download";
import { DeletedProjectsPanel } from "./DeletedProjectsPanel";
import { MediaStorageSection } from "./media-storage/MediaStorageSection";
import { SettingCard, SettingRow, SettingsPageHeader } from "./SettingRows";

const LANGUAGE_ITEMS = SUPPORTED_LANGUAGES.map((lang) => ({ value: lang, label: LANGUAGE_DISPLAY_LABELS[lang] }));

function isSupportedLanguage(value: unknown): value is SupportedLanguage {
  return SUPPORTED_LANGUAGES.includes(value as SupportedLanguage);
}

/** 通用页内的锚点分区：深链 section=media-storage / focus=deleted-projects 打开通用页并滚到对应位置。 */
const ANCHORS = {
  "media-storage": "settings-media-storage",
  "deleted-projects": "settings-deleted-projects",
};

export function GeneralSettingsView({ anchor }: { anchor: SettingsSection }) {
  const { t } = useTranslation("dashboard");
  const focus = new URLSearchParams(useSearch()).get("focus");
  const anchorId = anchor === "media-storage" ? ANCHORS[anchor] : focus === "deleted-projects" ? ANCHORS[focus] : null;
  useEffect(() => {
    if (!anchorId) return;
    const target = document.getElementById(anchorId);
    if (!target) return;
    target.focus({ preventScroll: true });
    // 存储配置和已删除项目会分批返回，只在锚点仍有焦点时跟随布局变化。
    return scrollIntoViewUntilSettled(target, { block: "start" }, "blur");
  }, [anchorId]);

  return (
    <div className="flex flex-col gap-6">
      <SettingsPageHeader title={t("settings_nav_general")} description={t("settings_general_desc")} />
      <SettingCard>
        <LanguageRow />
        <SettingRow
          label={<span className="text-sm font-medium">{t("settings_nav_providers")}</span>}
          description={t("model_selection_desc")}
        >
          <Link href={settingsSectionPath("default-models")} replace
            className={buttonVariants({ variant: "outline", size: "sm" })}>
            {t("settings_default_models")} <ChevronRight aria-hidden data-icon="inline-end" />
          </Link>
        </SettingRow>
      </SettingCard>

      <div tabIndex={-1} id={ANCHORS["media-storage"]} className="scroll-mt-6">
        <MediaStorageSection />
      </div>

      <SettingCard title={t("settings_login_title")}>
        <LoginRow />
      </SettingCard>

      <SettingCard title={t("diagnostics_section_title")}>
        <DiagnosticsRow />
      </SettingCard>

      <DeletedProjectsSection id={ANCHORS["deleted-projects"]} />
    </div>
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
      <Button variant="outline" onClick={() => void download()} disabled={downloading}>
        {downloading ? <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" /> : <Download aria-hidden data-icon="inline-start" />}
        {downloading ? t("diagnostics_downloading") : t("diagnostics_download")}
      </Button>
    </SettingRow>
  );
}

function DeletedProjectsSection({ id }: { id?: string }) {
  const { t } = useTranslation("dashboard");
  const headingId = useId();
  return (
    <section tabIndex={-1} id={id} aria-labelledby={headingId} className="flex scroll-mt-6 flex-col gap-3">
      <h3 id={headingId} className="text-base font-semibold tracking-tight">
        {t("lobby_deleted_projects")}
      </h3>
      <DeletedProjectsPanel openHref={studioProjectPath} />
    </section>
  );
}
