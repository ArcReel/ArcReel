import type { DirectorShot, DirectorState } from "@/api/director";
import { apiTransport } from "@/api/transport";
import type { DirectorScene } from "@/types/director";

export const templates = ["single", "dialogue", "reverse", "trio"] as const;
type Template = typeof templates[number];
export const minimumCast: Record<Template, number> = { single: 1, dialogue: 2, reverse: 2, trio: 3 };
export type Action = Template | "text" | "inspect";

type WarningCode = "out_of_frame" | "occluded" | "identity_changed" | "axis_crossed" | "direction_changed";
export interface Proposal {
  scene: DirectorScene;
  warnings: { code: WarningCode; subjects: string[] }[];
  compared_previous: boolean;
  binding_token: string;
  revision: number;
  script_fingerprint: string;
  stale: boolean;
}

export function requestPlan(
  { projectName, episode, resourceId }: DirectorShot,
  action: Action,
  state: DirectorState,
  scene: DirectorScene,
  includePrevious: boolean,
  signal: AbortSignal,
) {
  const root = `/projects/${encodeURIComponent(projectName)}/episodes/${episode}/shots/${encodeURIComponent(resourceId)}/director`;
  const post = (path: string, body: object) => apiTransport.request<Proposal>(`${root}/${path}`, {
    method: "POST", body: JSON.stringify(body), signal,
  });
  if (action === "inspect") return post("continuity", { scene });
  if (action === "text") return post("propose/text", {
    binding_token: state.binding_token,
    expected_revision: state.revision,
    expected_script_fingerprint: state.script_fingerprint,
    confirmed: true,
    include_previous: includePrevious,
  });
  return post("propose", { template: action });
}
