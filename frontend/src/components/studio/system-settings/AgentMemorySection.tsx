import { MemoryWorkspace } from "../shared/memory/MemoryWorkspace";

export function AgentMemorySection() {
  return <MemoryWorkspace scope={{ level: "user" }} />;
}
