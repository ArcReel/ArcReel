import type { EditTimelineSummary } from "@/types/edit-timeline";
import type { ShotEvaluation } from "@/types/media-evaluation";
import { apiTransport } from "./transport";

export function trimRescue(project: string, timeline: EditTimelineSummary, id: string, flag: ShotEvaluation) {
  return apiTransport.request(
    `/projects/${encodeURIComponent(project)}/edit-timelines/${encodeURIComponent(timeline.id)}/trim-rescue`,
    {
      method: "POST",
      body: JSON.stringify({
        base_revision: timeline.revision, resource_id: id, resource_type: flag.resource_type, expected_video_version: flag.version, use_recommended_out: true,
      }),
    },
  );
}
