import { StageColumns } from "../StudioStageColumns";
import { useStudioProject } from "../studio-context";
import { ShotReadContext, useShotStageRead } from "./episode-shots";
import { EpisodeGridsProvider } from "./ShotGridSplit";
import { ShotInspector, ShotInspectorTitle } from "./ShotInspector";
import { PreviewActionsProvider } from "./ShotPreviewLayout";
import { ShotsStage } from "./ShotsStage";

export function ShotsWorkspace() {
  const read = useShotStageRead();
  const project = useStudioProject();
  return (
    <ShotReadContext.Provider value={read}>
      <EpisodeGridsProvider enabled={read.status === "ready" && read.kind !== "video_units" && project?.content_mode !== "ad"}>
        <PreviewActionsProvider>
          <StageColumns
            stage={<ShotsStage />}
            inspector={<ShotInspector />}
            title={<ShotInspectorTitle />}
          />
        </PreviewActionsProvider>
      </EpisodeGridsProvider>
    </ShotReadContext.Provider>
  );
}
