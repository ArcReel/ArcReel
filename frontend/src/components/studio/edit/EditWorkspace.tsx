import { StageColumns } from "../StudioStageColumns";
import { useStudio } from "../studio-context";
import { EditBin } from "./EditBin";
import { EditInspector, EditInspectorTitle } from "./EditInspector";
import { EditSessionProvider } from "./edit-session";
import { EditStageBody } from "./EditStage";

export function EditWorkspace({ episode }: { episode: number }) {
  const { location } = useStudio();
  return (
    <EditSessionProvider key={JSON.stringify([location.project, episode])} episode={episode}>
      <StageColumns
        stage={<EditStageBody />}
        bin={<EditBin />}
        title={<EditInspectorTitle />}
        inspector={<EditInspector />}
      />
    </EditSessionProvider>
  );
}
