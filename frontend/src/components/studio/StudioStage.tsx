import { PreviewActions, PreviewActionsProvider } from "./shots/ShotPreviewLayout";
import { useWindowChrome } from "@/desktop/host";
import { lazyNamed, preloadOnIdle } from "@/utils/lazy-component";
import { Suspense, useContext, useEffect, type CSSProperties, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { useHistoryState } from "wouter/use-browser-location";
import { X } from "lucide-react";
import { MobileSheet } from "./mobile/MobileSheet";
import { ColumnResize } from "./layout/ColumnResize";
import { MaterialLibrary } from "./materials/MaterialLibrary";
import { AssetStage } from "./assets/AssetStage";
import { Button } from "@/components/ui/button";
import { useStudio, useStudioProject } from "./studio-context";
import { buildStudioPath, type StudioStage } from "./studio-location";
import { useStudioStore } from "./studio-store";
import { InspectorSkeleton, ProjectSettingsSkeleton, ShotsStageSkeleton, SourceDeskSkeleton } from "./shared/StudioSkeleton";
import { useInspectorPresence } from "./shared/useInspectorPresence";
import { StudioTopBar } from "./StudioTopBar";
import { ScriptContext, useScriptManuscript } from "./script/useScriptManuscript";
import { ScriptOutlineInspector, ScriptOutlineTitle } from "./script/ScriptOutlineInspector";
import { ScriptEditor } from "./script/ScriptEditor";
import { ShotReadContext, useEpisodeScript, useShotStageRead } from "./shots/episode-shots";
import { ShotInspector, ShotInspectorTitle } from "./shots/ShotInspector";
import { EpisodeGridsProvider } from "./shots/ShotGridSplit";
import { ShotsStage } from "./shots/ShotsStage";
import { EditBin } from "./edit/EditBin";
import { EditInspector, EditInspectorTitle } from "./edit/EditInspector";
import { EditSessionProvider } from "./edit/edit-session";
import { EditStageBody } from "./edit/EditStage";

/**
 * 工作区：顶栏 + 中区（素材库 | 舞台 | 检查器）。宽度全部来自列宽方案，挂载内容不自行测量视口。
 *
 * 挂载位（下游票替换对应组件即可，壳层、列宽与导航不变）：
 * - STAGE_MOUNTS[stage].stage      舞台（脚本 C2/C5、分镜 D4/D5、剪辑 E3）
 * - STAGE_MOUNTS[stage].inspector  检查器内容，自行安排滚动区与底部固定区（InspectorScroll 为只需滚动的内容）。
 *                                  资产详情与网格一起挂载；分镜草稿存在检查器之外，展开或收起 Agent 时保留。
 * - STAGE_MOUNTS[stage].title      检查器标题，缺省为「检查器」。
 * - STAGE_MOUNTS.edit.bin          剪辑素材库，按 layout.bin 选择列宽或底部面板
 * - data-studio-mount             剪辑舞台的预览与导出
 * - StudioProjectSettings          项目设置（导航岛与内容岛，自行排版）
 */
interface StageMount {
  stage: () => ReactNode;
  inspector: () => ReactNode;
  title?: () => ReactNode;
  bin?: () => ReactNode;
}

const StudioProjectSettings = lazyNamed(() => import("./settings/StudioProjectSettings"), "default", {
  reloadKey: "StudioProjectSettings",
});
const Source = lazyNamed(() => import("./StudioProjectSource"), "default", { reloadKey: "StudioProjectSource" });
export const warmProjectSource = Source.preload;
export const warmProjectSettings = StudioProjectSettings.preload;

function StageLoading({ source = false }: { source?: boolean }) {
  const { layout } = useStudio();
  return <StageColumns stage={source || layout.mode === "mobile" ? <SourceDeskSkeleton /> : <ShotsStageSkeleton />} title={<div className="sg-skeleton-delayed sg-skeleton-pulse h-4 w-20 rounded-lg bg-foreground/10" />}
    inspector={<InspectorScroll><InspectorSkeleton /></InspectorScroll>} />;
}

function SourceWorkspace() {
  const { t } = useTranslation("dashboard");
  return <Source>{(stage, inspector) => (
    <StageColumns stage={stage} title={<h2 className="flex-1 text-sm font-semibold">{t("project_overview")}</h2>}
      inspector={inspector && <InspectorScroll>{inspector}</InspectorScroll>} />
  )}</Source>;
}

const STAGE_MOUNTS: Record<StudioStage, StageMount> = {
  script: { stage: () => <ScriptEditor />, inspector: () => <InspectorScroll><ScriptOutlineInspector /></InspectorScroll>, title: () => <ScriptOutlineTitle /> },
  shots: { stage: () => <ShotsStage />, inspector: () => <ShotInspector />, title: () => <ShotInspectorTitle /> },
  edit: {
    stage: () => <EditStageBody />,
    title: () => <EpisodeOnly><EditInspectorTitle /></EpisodeOnly>,
    inspector: () => <EpisodeOnly><EditInspector /></EpisodeOnly>,
    bin: () => <EpisodeOnly><EditBin /></EpisodeOnly>,
  },
};

/** 剪辑素材库与检查器只在选中分集时读取剪辑状态。 */
function EpisodeOnly({ children }: { children: ReactNode }) {
  const { location } = useStudio();
  return location.episode === null ? null : children;
}

/** 脚本和分镜共用分集脚本投影，只有分镜阶段请求产物状态。 */
function ShotScope({ children }: { children: ReactNode }) {
  const read = useShotStageRead();
  const project = useStudioProject();
  return <ShotReadContext.Provider value={read}>
    <EpisodeGridsProvider enabled={read.status === "ready" && read.kind !== "video_units" && project?.content_mode !== "ad"}>
      <PreviewActionsProvider>{children}</PreviewActionsProvider>
    </EpisodeGridsProvider>
  </ShotReadContext.Provider>;
}

function ScriptScope({ children, episode }: { children: ReactNode; episode: number }) {
  const read = useEpisodeScript();
  const script = useScriptManuscript(episode, read);
  return <ScriptContext.Provider value={script}>{children}</ScriptContext.Provider>;
}

function StageScope({ children }: { children: ReactNode }) {
  const { location } = useStudio();
  if (location.view !== "workbench") return children;
  if (location.stage === "script" && location.episode !== null) return (
    <ScriptScope key={JSON.stringify([location.project, location.episode])} episode={location.episode}>
      {children}
    </ScriptScope>
  );
  if (location.stage === "shots") return <ShotScope>{children}</ShotScope>;
  if (location.stage !== "edit" || location.episode === null) return children;
  return (
    <EditSessionProvider key={JSON.stringify([location.project, location.episode])} episode={location.episode}>
      {children}
    </EditSessionProvider>
  );
}

function InspectorScroll({ children }: { children: ReactNode }) {
  return <div className="relative min-h-0 flex-1 overflow-y-auto p-3">{children}</div>;
}

export function StudioWorkArea() {
  useEffect(() => preloadOnIdle(() => {
    warmProjectSource();
    warmProjectSettings();
  }), []);
  const chrome = useWindowChrome();
  const { location, layout } = useStudio();
  const mobile = layout.mode === "mobile";
  const mount = STAGE_MOUNTS[location.stage];
  return (
    <div data-testid="studio-workarea" className={`relative flex min-h-0 min-w-0 flex-col ${mobile ? "flex-1" : chrome ? "gap-0" : "gap-(--studio-gap)"}`}>
      {(mobile || chrome === null) && <StudioTopBar />}
      {location.view === "settings" ? (
        <Suspense fallback={<ProjectSettingsSkeleton />}><StudioProjectSettings key={location.project} /></Suspense>
      ) : location.view === "source" ? (
        <Suspense fallback={<StageLoading source />}><SourceWorkspace /></Suspense>
      ) : location.view === "workbench" && location.episode === null ? (
        <StageLoading />
      ) : location.view === "materials" ? (
        <MaterialLibrary projectName={location.project} />
      ) : location.view === "assets" ? (
        <AssetStage>{(stage, inspector) => <StageColumns stage={stage} inspector={inspector} />}</AssetStage>
      ) : (
        <StageScope>
          <StageColumns stage={mount.stage()} bin={mount.bin?.()}
            title={mount.title?.()} inspector={mount.inspector()} />
        </StageScope>
      )}
    </div>
  );
}

function StageColumns({ stage, title, inspector, bin }: {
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
