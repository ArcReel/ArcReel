import { useTranslation } from "react-i18next";

import type { SettingsSection } from "@/app-routes";
import { ProviderSection } from "../ProviderSection";
import { AssetLibrarySection } from "./asset-library/AssetLibrarySection";
import { EndpointsSection } from "./endpoints/EndpointsSection";
import { MarketSection } from "./market/MarketSection";
import { MediaModelSection } from "./MediaModelSection";
import { SubnavPage, type SubnavItem } from "./SettingsSubnav";

/** 全局设置「供应商」页体（G3 #4513 整页替换的挂载点）：原样挂载现有分区。 */
export function ProvidersSettingsPage({ section }: { section: SettingsSection }) {
  const { t } = useTranslation("dashboard");
  const items: SubnavItem[] = [
    { section: "providers", label: t("providers"), tier: "bleed" },
    { section: "default-models", label: t("settings_default_models"), tier: "constrained" },
    { section: "asset-library", label: t("settings_asset_library"), tier: "constrained" },
    { section: "endpoints", label: t("ce_section_title"), tier: "bleed", advanced: true },
    { section: "market", label: t("market_section_title"), tier: "full", advanced: true },
  ];
  return (
    <SubnavPage label={t("settings_nav_providers")} items={items} active={section}>
      <ProvidersSectionContent section={section} />
    </SubnavPage>
  );
}

function ProvidersSectionContent({ section }: { section: SettingsSection }) {
  switch (section) {
    case "default-models":
      return <MediaModelSection />;
    case "asset-library":
      return <AssetLibrarySection />;
    case "endpoints":
      return <EndpointsSection />;
    case "market":
      return <MarketSection />;
    default:
      return <ProviderSection />;
  }
}
