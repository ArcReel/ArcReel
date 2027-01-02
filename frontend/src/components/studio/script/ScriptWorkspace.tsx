import type { ReactNode } from "react";
import { InspectorScroll, StageColumns } from "../StudioStageColumns";
import { useEpisodeScript } from "../shots/episode-shots";
import { useStudio } from "../studio-context";
import { ScriptEditor } from "./ScriptEditor";
import { ScriptOutlineInspector, ScriptOutlineTitle } from "./ScriptOutlineInspector";
import { ScriptContext, useScriptManuscript } from "./useScriptManuscript";

function ScriptScope({ children, episode }: { children: ReactNode; episode: number }) {
  const read = useEpisodeScript();
  const script = useScriptManuscript(episode, read);
  return <ScriptContext.Provider value={script}>{children}</ScriptContext.Provider>;
}

export function ScriptWorkspace({ episode }: { episode: number }) {
  const { location } = useStudio();
  return (
    <ScriptScope key={JSON.stringify([location.project, episode])} episode={episode}>
      <StageColumns
        stage={<ScriptEditor />}
        inspector={<InspectorScroll><ScriptOutlineInspector /></InspectorScroll>}
        title={<ScriptOutlineTitle />}
      />
    </ScriptScope>
  );
}
