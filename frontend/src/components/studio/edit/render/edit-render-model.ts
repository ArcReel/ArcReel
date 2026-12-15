import type { EditTimelineIssueRef } from "@/types";
import type { TimelineNarration } from "@/types/edit-timeline";

export function blockingIssues<T extends EditTimelineIssueRef>(
  issues: readonly T[],
  narration?: TimelineNarration,
): T[] {
  return issues.filter(
    (issue) =>
      issue.severity === "blocking" &&
      (issue.applies_to === "all" || (narration === "with_narration" && issue.applies_to === "with_narration")),
  );
}

export function issueUnitIds(issues: readonly EditTimelineIssueRef[]): string[] {
  return [...new Set(issues.flatMap((issue) => (issue.unit_id ? [issue.unit_id] : [])))];
}

/** Count clip uses for the cut, but quote each missing source shot only once. */
export function composition(clips: readonly { id: string }[], schedule: readonly {
  clip_id: string; video_path: string; is_image: boolean;
}[]) {
  const sources = new Map(schedule.map((c) => [c.clip_id, c]));
  const counts = { video: 0, image: 0, placeholder: 0 };
  for (const clip of clips) {
    const source = sources.get(clip.id);
    counts[!source?.video_path ? "placeholder" : source.is_image ? "image" : "video"]++;
  }
  return counts;
}

export function missingShots(clips: readonly { status: string; unit_id: string }[]) {
  return [...new Set(clips.filter((c) => c.status === "video_missing").map((c) => c.unit_id))];
}
