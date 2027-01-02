import { useTranslation } from "react-i18next";

import type { SettingsSection } from "@/app-routes";
import { LazyBoundary } from "@/components/shared/LazyBoundary";
import { lazyNamed } from "@/utils/lazy-component";
import { FileRowsSkeleton } from "../shared/StudioSkeleton";
import { ProviderSection } from "./ProviderSection";
import { SubnavPage, type SubnavItem } from "./SettingsSubnav";

const AssetLibrarySection = lazyNamed(() => import("./asset-library/AssetLibrarySection"), "AssetLibrarySection");
const EndpointsSection = lazyNamed(() => import("./endpoints/EndpointsSection"), "EndpointsSection");
const MediaModelSection = lazyNamed(() => import("./MediaModelSection"), "MediaModelSection");

function preloadProviderSection(section: SettingsSection) {
  if (section === "default-models") MediaModelSection.preload();
  else if (section === "endpoints") EndpointsSection.preload();
  else if (section === "asset-library") AssetLibrarySection.preload();
}

export function ProvidersSettingsView({ section }: { section: SettingsSection }) {
  const { t } = useTranslation("dashboard");
  const items: SubnavItem[] = [
    { section: "providers", label: t("provider_plans"), tier: "bleed" },
    { section: "default-models", label: t("settings_default_models"), tier: "constrained" },
    { section: "endpoints", label: t("provider_endpoints"), tier: "bleed", advanced: true },
    { section: "asset-library", label: t("settings_asset_library"), tier: "constrained", advanced: true },
  ];
  return (
    <SubnavPage label={t("settings_nav_providers")} items={items} active={section} onPrefetch={preloadProviderSection}>
      <ProvidersSectionContent section={section} />
    </SubnavPage>
  );
}

function ProvidersSectionContent({ section }: { section: SettingsSection }) {
  switch (section) {
    case "default-models":
      return <LazyBoundary variant="pane" fallback={<FileRowsSkeleton />}><MediaModelSection /></LazyBoundary>;
    case "asset-library":
      return <LazyBoundary variant="pane" fallback={<FileRowsSkeleton />}><AssetLibrarySection /></LazyBoundary>;
    case "endpoints":
      return <LazyBoundary variant="pane" fallback={<FileRowsSkeleton />}><EndpointsSection /></LazyBoundary>;
    default:
      return <ProviderSection />;
  }
}
