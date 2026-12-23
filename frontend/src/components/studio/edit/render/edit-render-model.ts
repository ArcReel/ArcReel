import type { EditTimelineIssueRef, RenderKind, SubtitleMode } from "@/types";
import type { EditTimelineIssueCode, TimelineNarration } from "@/types/edit-timeline";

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

const CUTS = ["final_cut", "jianying_draft"] as const;

/** 导出弹窗逐条列出的问题，以及各自影响哪些格式。缺片类阻断由缺口清单列出，不在此重复。 */
const LISTED_ISSUES: Partial<Record<EditTimelineIssueCode, readonly RenderKind[]>> = {
  material_missing: [...CUTS, "animatic"],
  narration_missing: CUTS,
  hold_too_long: CUTS,
  narration_overrun: [...CUTS, "animatic"],
  narration_source_collision: CUTS,
  subtitle_missing_glyphs: [...CUTS, "animatic", "pdf"],
};

/** 会影响所选文件的问题，阻断的排在前面。预演没有旁白和字幕开关：旁白跟随项目，字幕始终烧入。 */
export function exportIssues<T extends EditTimelineIssueRef>(
  issues: readonly T[],
  { kind, narration, narrationAvailable, subtitles }: {
    kind: RenderKind; narration: TimelineNarration; narrationAvailable: boolean; subtitles: SubtitleMode;
  },
): T[] {
  const voiced = kind === "animatic" ? narrationAvailable : narration === "with_narration";
  const listed = issues.filter(({ code, applies_to }) =>
    LISTED_ISSUES[code]?.includes(kind) &&
    (applies_to === "all" || voiced) &&
    !(code === "subtitle_missing_glyphs" && kind === "final_cut" && subtitles === "no_subtitles"));
  return listed.sort((a, b) => Number(b.severity === "blocking") - Number(a.severity === "blocking"));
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
