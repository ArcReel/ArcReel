import { lazy, Suspense, useState, type CSSProperties, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { X } from "lucide-react";
import { ColumnResize } from "./layout/ColumnResize";
import { AssetStage } from "./assets/AssetStage";
import { Button } from "@/components/ui/button";
import { useStudio } from "./studio-context";
import type { StudioStage } from "./studio-location";
import { useStudioStore } from "./studio-store";
import { StudioFailureCanvas, StudioPendingProvider } from "./StudioPendingItems";
import { InspectorSkeleton, SourceDeskSkeleton } from "./shared/StudioSkeleton";
import { StudioTopBar } from "./StudioTopBar";
import { StageHeader } from "./StageHeader";
import { ScriptContext, useScriptManuscript } from "./script/useScriptManuscript";
import { ScriptOutlineInspector, ScriptOutlineTitle } from "./script/ScriptOutlineInspector";
import { ScriptEditor } from "./script/ScriptEditor";
import { ShotReadContext, useEpisodeScript, useShotStageRead } from "./shots/episode-shots";
import { ShotInspector, ShotInspectorTitle } from "./shots/ShotInspector";
import { StudioExport } from "./StudioExport";
import { StudioProjectSettings } from "./settings/StudioProjectSettings";
import { ShotsStage } from "./shots/ShotsStage";
import { EditBin } from "./edit/EditBin";
import { EditInspector } from "./edit/EditInspector";
import { EditSessionProvider } from "./edit/edit-session";
import { EditStageBody, TimelinePicker } from "./edit/EditStage";

/**
 * 工作区：顶栏 + 中区（素材库 | 舞台 | 检查器）。宽度全部来自列宽方案，挂载内容不自行测量视口。
 *
 * 挂载位（下游票替换对应组件即可，壳层、列宽与导航不变）：
 * - STAGE_MOUNTS[stage].stage      舞台（脚本 C2/C5、分镜 D4/D5、剪辑 E3）
 * - STAGE_MOUNTS[stage].inspector  检查器内容，自行安排滚动区与底部固定区（InspectorScroll 为只需滚动的内容）。
 *                                  资产详情与网格一起挂载；分镜草稿存在检查器之外，展开或收起 Agent 时保留。
 * - STAGE_MOUNTS[stage].title      检查器标题，缺省为「检查器」。
 * - STAGE_MOUNTS.edit.bin          剪辑素材库，按 layout.bin 的 full / narrow 两种宽度排版
 * - data-studio-mount             剪辑舞台的预览与导出
 * - StudioProjectSettings          项目设置（导航岛与内容岛，自行排版）
 */
interface StageMount {
  stage: () => ReactNode;
  inspector: () => ReactNode;
  title?: () => ReactNode;
  bin?: () => ReactNode;
}

const loadSource = () => import("./StudioProjectSource");
const LazySource = lazy(loadSource);
let prefetchedSource: Awaited<ReturnType<typeof loadSource>> | undefined;

export function warmProjectSource() {
  // 即使模块已在浏览器缓存中，首次渲染 lazy 仍会挂起一次。
  void loadSource().then(module => { prefetchedSource = module; }).catch(() => undefined);
}

function SourceLoading() {
  return <StageColumns stage={<SourceDeskSkeleton />} title={<div className="h-4 w-20 rounded-lg bg-foreground/10" />}
    inspector={<InspectorScroll><InspectorSkeleton /></InspectorScroll>} />;
}

function SourceWorkspace() {
  const { t } = useTranslation("dashboard");
  // 本次挂载固定组件类型，避免稍后完成的预取重置编辑中的原文。
  const [Source] = useState(() => prefetchedSource?.default ?? LazySource);
  return <Source>{(stage, inspector) => (
    <StageColumns stage={stage} title={<h2 className="flex-1 text-sm font-semibold">{t("project_overview")}</h2>}
      inspector={<InspectorScroll>{inspector}</InspectorScroll>} />
  )}</Source>;
}

const STAGE_MOUNTS: Record<StudioStage, StageMount> = {
  script: { stage: () => <ScriptEditor />, inspector: () => <InspectorScroll><ScriptOutlineInspector /></InspectorScroll>, title: () => <ScriptOutlineTitle /> },
  shots: { stage: () => <ShotsStage />, inspector: () => <ShotInspector />, title: () => <ShotInspectorTitle /> },
  edit: {
    stage: () => <EditStage />,
    inspector: () => <EpisodeOnly><InspectorScroll><EditInspector /></InspectorScroll></EpisodeOnly>,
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
  return <ShotReadContext.Provider value={read}>{children}</ShotReadContext.Provider>;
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
  const { location } = useStudio();
  const mount = STAGE_MOUNTS[location.stage];
  return (
    <StudioPendingProvider>
      <div data-testid="studio-workarea" className="relative flex min-h-0 min-w-0 flex-col gap-(--studio-gap)">
        <StudioTopBar />
        {location.view === "settings" ? (
          <StudioProjectSettings key={location.project} />
        ) : location.view === "source" ? (
          <Suspense fallback={<SourceLoading />}><SourceWorkspace /></Suspense>
        ) : (
          <StageScope>
            <StageColumns stage={location.episode !== null ? mount.stage() : <SourceDeskSkeleton />} bin={mount.bin?.()}
              title={mount.title?.()} inspector={mount.inspector()} />
          </StageScope>
        )}
      </div>
    </StudioPendingProvider>
  );
}

function StageColumns({ stage, title, inspector, bin }: {
  stage: ReactNode; title?: ReactNode; inspector: ReactNode; bin?: ReactNode;
}) {
  const { t } = useTranslation("dashboard");
  const { location, layout } = useStudio();
  const inspectorVisible = layout.inspectorPx > 0;
  const innerVars = {
    "--studio-inner": [layout.binPx ? `${layout.binPx}px` : null, "minmax(0,1fr)", inspectorVisible ? `${layout.inspectorPx}px` : null]
      .filter(Boolean)
      .join(" "),
  } as CSSProperties;

  return (
    <>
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
        {location.view === "assets" ? <AssetStage /> : (
          <>
            <main data-testid="studio-stage" data-stage-content={location.view === "source" ? "source" : location.stage} className="surface-island flex min-h-0 min-w-0 flex-col overflow-hidden">
              {stage}
            </main>
            {inspectorVisible ? <Inspector title={title}>{inspector}</Inspector> : null}
          </>
        )}
      </div>
      {location.view !== "assets" && layout.mode === "drawers" && layout.inspector === "drawer" ? <InspectorOverlay title={title}>{inspector}</InspectorOverlay> : null}
    </>
  );
}

function InspectorHeader({ closable, title }: { closable: boolean; title?: ReactNode }) {
  const { t } = useTranslation("dashboard");
  const setDrawerOpen = useStudioStore((s) => s.setInspectorDrawerOpen);
  return (
    <div className="flex h-10 shrink-0 items-center gap-1 border-b border-border px-3">
      {title ?? <h2 className="min-w-0 flex-1 truncate text-sm font-semibold">{t("studio_inspector")}</h2>}
      {closable ? (
        <Button
          variant="ghost"
          size="icon-sm"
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

function Inspector({ children, title }: { children: ReactNode; title?: ReactNode }) {
  const { t } = useTranslation("dashboard");
  const { layout } = useStudio();
  return (
    <aside
      aria-label={t("studio_inspector")}
      data-testid="studio-inspector"
      className="surface-island flex min-h-0 min-w-0 flex-col overflow-hidden"
    >
      <InspectorHeader closable={layout.inspectorDocked} title={title} />
      <div className="flex min-h-0 flex-1 flex-col">{children}</div>
    </aside>
  );
}

/** 视口 < 1180：检查器覆盖在舞台右侧，打开时不推开其他栏。 */
function InspectorOverlay({ children, title }: { children: ReactNode; title?: ReactNode }) {
  const { t } = useTranslation("dashboard");
  const { layout } = useStudio();
  const open = useStudioStore((s) => s.inspectorDrawerOpen);
  if (!open) return null;
  return (
    <aside
      aria-label={t("studio_inspector")}
      data-testid="studio-inspector"
      data-studio-drawer="inspector"
      data-overlay="true"
      style={{ "--studio-drawer-w": `${layout.inspectorDrawerPx}px` } as CSSProperties}
      className="surface-island absolute inset-y-(--studio-gap) right-(--studio-gap) z-10 flex w-(--studio-drawer-w) flex-col overflow-hidden shadow-overlay"
    >
      <InspectorHeader closable title={title} />
      <div className="flex min-h-0 flex-1 flex-col">{children}</div>
    </aside>
  );
}

function EditStage() {
  const { t } = useTranslation("dashboard");
  return (
    <>
      <StageHeader title={t("studio_stage_edit")}>
        <TimelinePicker />
        <StudioExport />
      </StageHeader>
      <EditStageBody />
      <div className="flex max-h-44 shrink-0 flex-col px-3 pb-3 empty:hidden">
        <StudioFailureCanvas />
      </div>
    </>
  );
}
