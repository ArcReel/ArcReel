import { useWindowChrome } from "@/desktop/host";
import { LazyBoundary } from "@/components/shared/LazyBoundary";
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
        <LazyBoundary variant="pane" fallback={<ProjectSettingsSkeleton />}><StudioProjectSettings key={location.project} /></LazyBoundary>
      ) : location.view === "source" ? (
        <LazyBoundary variant="pane" fallback={<StageLoading source />}><SourceWorkspace /></LazyBoundary>
      ) : location.view === "materials" ? (
        <LazyBoundary variant="pane" fallback={<StageLoading />}><MaterialLibrary projectName={location.project} /></LazyBoundary>
      ) : location.view === "assets" ? (
        <LazyBoundary variant="pane" fallback={<StageLoading />}><AssetWorkspace /></LazyBoundary>
      ) : location.episode === null ? (
        <StageLoading />
      ) : (
        <LazyBoundary variant="pane" key={location.stage} fallback={<StageLoading />}>
          {location.stage === "script" ? (
            <ScriptWorkspace episode={location.episode} />
          ) : location.stage === "shots" ? (
            <ShotsWorkspace />
          ) : (
            <EditWorkspace episode={location.episode} />
          )}
        </LazyBoundary>
      )}
    </div>
  );
}
