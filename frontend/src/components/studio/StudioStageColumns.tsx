import { PreviewActions } from "./shots/ShotPreviewLayout";
import { useContext, useEffect, type CSSProperties, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { useHistoryState } from "wouter/use-browser-location";
import { X } from "lucide-react";
import { MobileSheet } from "./mobile/MobileSheet";
import { ColumnResize } from "./layout/ColumnResize";
import { Button } from "@/components/ui/button";
import { useStudio } from "./studio-context";
import { buildStudioPath } from "./studio-location";
import { useStudioStore } from "./studio-store";
import { useInspectorPresence } from "./shared/useInspectorPresence";

export function InspectorScroll({ children }: { children: ReactNode }) {
  return <div className="relative min-h-0 flex-1 overflow-y-auto p-3">{children}</div>;
}

export function StageColumns({ stage, title, inspector, bin }: {
  stage: ReactNode; title?: ReactNode; inspector: ReactNode; bin?: ReactNode;
}) {
  const { t } = useTranslation("dashboard");
  const { location, layout } = useStudio();
  const canvas = (location.view === "workbench" && location.stage === "edit") ||
    (location.view === "source" && inspector === null);
  if (layout.mode === "mobile") {
    return <>
      <main data-testid="studio-stage" data-stage-content={location.view === "workbench" ? location.stage : location.view}
        className={`flex min-h-0 w-full min-w-0 flex-1 flex-col overflow-hidden ${canvas ? "" : "bg-card"}`}>
        {stage}
      </main>
      {layout.inspector !== "off" && <InspectorOverlay title={title}>{inspector}</InspectorOverlay>}
      {layout.bin === "sheet" && bin && <MobileBin>{bin}</MobileBin>}
    </>;
  }
  const inspectorVisible = layout.inspectorPx > 0;
  const innerVars = {
    "--studio-inner": [layout.binPx ? `${layout.binPx}px` : null, "minmax(0,1fr)", inspectorVisible ? `${layout.inspectorPx}px` : null]
      .filter(Boolean)
      .join(" "),
  } as CSSProperties;

  return (
    <div style={innerVars} className="relative grid min-h-0 flex-1 grid-cols-(--studio-inner) gap-(--studio-gap)">
      {layout.binPx > 0 && bin ? (
        <aside
          aria-label={t("studio_bin")}
          data-testid="studio-bin"
          data-state={layout.bin}
          className="surface-island relative min-h-0 overflow-x-hidden overflow-y-auto p-2"
        >
          {bin}
        </aside>
      ) : null}
      {inspectorVisible && !layout.inspectorDocked && <ColumnResize column="inspector" />}
      <main data-testid="studio-stage" data-stage-content={location.view === "workbench" ? location.stage : location.view}
        className={canvas ? "flex min-h-0 min-w-0 flex-col gap-(--studio-gap)" : "surface-island flex min-h-0 min-w-0 flex-col overflow-hidden"}>
        {stage}
      </main>
      {layout.inspector !== "off" && <InspectorOverlay title={title}>{inspector}</InspectorOverlay>}
    </div>
  );
}

function MobileBin({ children }: { children: ReactNode }) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const open = useStudioStore(s => s.mobileOverlay === "bin");
  const setOverlay = useStudioStore(s => s.setMobileOverlay);
  const openMusicAt = useHistoryState<{ openMusicAt?: string } | null>()?.openMusicAt;
  const href = buildStudioPath(location);
  useEffect(() => {
    if (openMusicAt === href) setOverlay("bin");
  }, [href, openMusicAt, setOverlay]);
  return (
    <MobileSheet side="bottom" height="tall" className="h-[88dvh]" open={open && location.session === null}
      onOpenChange={next => setOverlay(next ? "bin" : "none")} aria-label={t("studio_bin")} data-testid="studio-bin-sheet">
      <div className="flex h-12 shrink-0 items-center border-b border-border px-3">
        <h2 className="flex-1 font-semibold">{t("studio_bin")}</h2>
        <Button variant="ghost" size="icon" className="size-10" aria-label={t("common:close")} onClick={() => setOverlay("none")}>
          <X aria-hidden />
        </Button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain p-3">{children}</div>
    </MobileSheet>
  );
}

function InspectorHeader({ closable, title }: { closable: boolean; title?: ReactNode }) {
  const { t } = useTranslation("dashboard");
  const setDrawerOpen = useStudioStore((s) => s.setInspectorDrawerOpen);
  return (
    <div className="flex h-10 shrink-0 items-center gap-1 border-b border-border px-3 max-md:h-12">
      {title ?? <h2 className="min-w-0 flex-1 truncate text-sm font-semibold">{t("studio_inspector")}</h2>}
      {closable ? (
        <Button
          variant="ghost"
          size="icon-sm"
          className="max-md:size-10"
          aria-label={t("studio_inspector_close")}
          title={t("studio_inspector_close")}
          onClick={() => setDrawerOpen(false)}
        >
          <X aria-hidden />
        </Button>
      ) : null}
    </div>
  );
}

function InspectorOverlay({ children, title }: { children: ReactNode; title?: ReactNode }) {
  const { t } = useTranslation("dashboard");
  const { layout, location } = useStudio();
  const isAsset = location.view === "assets";
  const open = useStudioStore(s => s.inspectorDrawerOpen);
  const setOverlay = useStudioStore(s => s.setMobileOverlay);
  const preview = useContext(PreviewActions);
  // 收起抽屉时保留资产草稿和取景框正在使用的生成操作。
  const keepMounted = isAsset || Boolean(preview?.image || preview?.video);
  const mobile = layout.mode === "mobile";
  const overlay = layout.mode === "drawers";
  const closed = layout.inspector === "drawer" && !open;
  const { panel, shown, closing } = useInspectorPresence<boolean, HTMLElement>(mobile || closed ? null : true);
  if (mobile) {
    const compact = location.view === "source" || (location.view === "workbench" && location.stage === "script");
    return (
      <MobileSheet side="bottom" height={compact ? "auto" : "tall"} className={compact ? "max-h-[88dvh]" : "h-[88dvh]"} keepMounted={keepMounted}
        open={open && location.session === null} onOpenChange={next => setOverlay(next ? "inspector" : "none")}
        aria-label={t("studio_inspector")} data-testid="studio-inspector">
        <InspectorHeader closable title={title} />
        <div className="flex min-h-0 min-w-0 flex-1 flex-col">{children}</div>
      </MobileSheet>
    );
  }
  if (!shown && !keepMounted) return null;
  return (
    <aside
      ref={panel}
      aria-label={t("studio_inspector")}
      data-testid="studio-inspector"
      data-asset={isAsset && location.selection?.kind === "asset" ? `${location.selection.asset_type}/${location.selection.asset_id}` : undefined}
      data-studio-drawer={overlay ? "inspector" : undefined}
      data-overlay={overlay || undefined}
      data-closing={closing || undefined}
      inert={closed}
      aria-hidden={closed || undefined}
      style={overlay ? { "--studio-drawer-w": `${layout.inspectorDrawerPx}px` } as CSSProperties : undefined}
      className={`surface-island min-h-0 min-w-0 flex-col overflow-hidden ${shown ? "flex" : "hidden"} ${overlay ? "sg-inspector-slide absolute inset-y-(--studio-gap) right-(--studio-gap) z-10 w-(--studio-drawer-w) shadow-overlay" : ""}`}
    >
      <InspectorHeader closable={layout.inspectorDocked || overlay} title={title} />
      <div className="flex min-h-0 flex-1 flex-col">{children}</div>
    </aside>
  );
}
