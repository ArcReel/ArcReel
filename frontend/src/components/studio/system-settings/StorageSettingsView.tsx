import { useId } from "react";
import { useTranslation } from "react-i18next";

import { type SettingsSection } from "@/app-routes";
import { DataDirectory } from "@/desktop/DesktopSettings";
import { getDesktopHost } from "@/desktop/host";
import { studioProjectPath } from "@/components/studio/studio-location";
import { DeletedProjectsPanel } from "./DeletedProjectsPanel";
import { MediaStorageSection } from "./media-storage/MediaStorageSection";
import { SubnavPage, type SubnavItem } from "./SettingsSubnav";

export function StorageSettingsView({ section }: { section: SettingsSection }) {
  const { t } = useTranslation("dashboard");
  const desktop = getDesktopHost();
  const items: SubnavItem[] = [
    { section: "media-storage", label: t("settings_media_storage"), tier: "constrained" },
    { section: "deleted-projects", label: t("settings_trash"), tier: "constrained" },
  ];
  return (
    <SubnavPage label={t("settings_nav_storage")} items={items} active={section}>
      {desktop?.capabilities.localDataDir && section !== "deleted-projects" && <DataDirectory desktop={desktop} />}
      {section === "deleted-projects" ? <DeletedProjectsSection />
        : <MediaStorageSection />}
    </SubnavPage>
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
