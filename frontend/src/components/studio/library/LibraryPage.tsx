import { useEffect } from "react";
import { useLocation, useSearch } from "wouter";
import { useTranslation } from "react-i18next";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { MaterialDraftCacheProvider } from "../materials/MaterialComposer";
import { MaterialLibrary } from "../materials/MaterialLibrary";
import { AssetLibraryPage } from "./AssetLibraryPage";

export function LibraryPage() {
  const { t } = useTranslation("dashboard");
  const [path, navigate] = useLocation();
  const search = useSearch();
  const query = new URLSearchParams(search);
  const confirm = useConfirmLeave();
  const legacyAssets = query.get("library") !== "assets" && (query.has("tab") || query.has("q"));
  const assets = query.get("library") === "assets" || legacyAssets;
  useEffect(() => {
    if (!legacyAssets) return;
    const next = new URLSearchParams(search);
    next.set("library", "assets");
    navigate(`${path}?${next.toString()}`, { replace: true });
  }, [legacyAssets, navigate, path, search]);
  const leading = (
    <>
      <h1 className="sr-only">{assets ? t("assets:library_title") : t("mat_global")}</h1>
      <SegmentedControl
        className="mat-nav shrink-0"
        label={t("studio_materials")}
        value={assets ? "assets" : "materials"}
        options={[
          { value: "materials", label: t("mat_materials") },
          { value: "assets", label: t("mat_assets") },
        ]}
        onChange={(value) => confirm(() => navigate(value === "assets" ? path + "?library=assets" : path))}
      />
    </>
  );
  return (
    <MaterialDraftCacheProvider>
      {assets ? <AssetLibraryPage leading={leading} /> : <MaterialLibrary leading={leading} />}
    </MaterialDraftCacheProvider>
  );
}
