import { MemoryWorkspace } from "../shared/memory/MemoryWorkspace";
import { AgentProfileStatusRow } from "./AgentProfileStatusRow";

export function ProjectMemoryCard({ projectName }: { projectName: string }) {
  return (
    <>
      <MemoryWorkspace key={projectName} scope={{ level: "project", projectName }} />
      <AgentProfileStatusRow projectName={projectName} />
    </>
  );
}
