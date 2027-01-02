import { useWindowChrome } from "@/desktop/host";
import { Suspense } from "react";
import { useTranslation } from "react-i18next";
import { useStudio } from "./studio-context";
import { InspectorSkeleton, ProjectSettingsSkeleton, ShotsStageSkeleton, SourceDeskSkeleton } from "./shared/StudioSkeleton";
import { StudioTopBar } from "./StudioTopBar";
import { InspectorScroll, StageColumns } from "./StudioStageColumns";
import {
  AssetWorkspace,
  EditWorkspace,
  MaterialLibrary,
  ScriptWorkspace,
  ShotsWorkspace,
  StudioProjectSettings,
  StudioProjectSource,
} from "./studio-stage-chunks";

/**
 * 工作区：顶栏 + 中区（素材库 | 舞台 | 检查器）。宽度全部来自列宽方案，挂载内容不自行测量视口。
 * 各舞台与视图按需分块加载，悬停或聚焦导航入口时预取对应分块。
 */
function StageLoading({ source = false }: { source?: boolean }) {
  const { layout } = useStudio();
  return <StageColumns stage={source || layout.mode === "mobile" ? <SourceDeskSkeleton /> : <ShotsStageSkeleton />} title={<div className="sg-skeleton-delayed sg-skeleton-pulse h-4 w-20 rounded-lg bg-foreground/10" />}
    inspector={<InspectorScroll><InspectorSkeleton /></InspectorScroll>} />;
}

function SourceWorkspace() {
  const { t } = useTranslation("dashboard");
  return <StudioProjectSource>{(stage, inspector) => (
    <StageColumns stage={stage} title={<h2 className="flex-1 text-sm font-semibold">{t("project_overview")}</h2>}
      inspector={inspector && <InspectorScroll>{inspector}</InspectorScroll>} />
  )}</StudioProjectSource>;
}

export function StudioWorkArea() {
  const chrome = useWindowChrome();
  const { location, layout } = useStudio();
  const mobile = layout.mode === "mobile";
  return (
    <div data-testid="studio-workarea" className={`relative flex min-h-0 min-w-0 flex-col ${mobile ? "flex-1" : chrome ? "gap-0" : "gap-(--studio-gap)"}`}>
      {(mobile || chrome === null) && <StudioTopBar />}
      {location.view === "settings" ? (
        <Suspense fallback={<ProjectSettingsSkeleton />}><StudioProjectSettings key={location.project} /></Suspense>
      ) : location.view === "source" ? (
        <Suspense fallback={<StageLoading source />}><SourceWorkspace /></Suspense>
      ) : location.view === "materials" ? (
        <Suspense fallback={<StageLoading />}><MaterialLibrary projectName={location.project} /></Suspense>
      ) : location.view === "assets" ? (
        <Suspense fallback={<StageLoading />}><AssetWorkspace /></Suspense>
      ) : location.episode === null ? (
        <StageLoading />
      ) : (
        <Suspense fallback={<StageLoading />}>
          {location.stage === "script" ? (
            <ScriptWorkspace episode={location.episode} />
          ) : location.stage === "shots" ? (
            <ShotsWorkspace />
          ) : (
            <EditWorkspace episode={location.episode} />
          )}
        </Suspense>
      )}
    </div>
  );
}
