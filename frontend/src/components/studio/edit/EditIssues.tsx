import { useId, type ReactNode } from "react";
import { cn } from "cn";
import { useTranslation } from "react-i18next";
import type { EditTimelineIssue, EditTimelineIssueCode, EditTimelineReadout } from "@/types/edit-timeline";
import { formatNameList } from "@/utils/list-format";
import { clipLabel } from "./timeline-format";

/** 剪辑时间线的问题清单：服务端按修订算出，点击带片段的问题选中该片段。 */
const ISSUE_DOT: Record<EditTimelineIssueCode, string> = {
  video_short: "bg-warn",
  video_unreadable: "bg-destructive",
  range_unknown: "bg-destructive",
  unit_deleted: "bg-destructive",
  unit_unused: "bg-muted-foreground",
  video_missing: "bg-destructive",
  hold_too_long: "bg-warn",
  narration_missing: "bg-destructive",
  narration_overrun: "bg-warn",
  narration_source_collision: "bg-warn",
  subtitle_missing_glyphs: "bg-warn",
  material_missing: "bg-destructive",
};

/** 问题清单里片段与音频的显示名。 */
export function issueLabels(readout: EditTimelineReadout, audioName: string): ReadonlyMap<string, string> {
  return new Map([
    ...readout.clips.map((clip, index) => [clip.id, clipLabel(clip, index)] as const),
    ...readout.audio_clips.map((sound) => [sound.id, sound.name || audioName] as const),
  ]);
}

export function IssueButton({ children, onClick }: { children: ReactNode; onClick: () => void }) {
  return <button type="button" onClick={onClick}
    className="focus-ring flex w-full items-start gap-2 rounded-xl border border-border/60 bg-muted/30 p-2.5 text-left text-xs leading-relaxed text-subtle-foreground hover:bg-muted">
    {children}
  </button>;
}

interface IssueListProps {
  title?: string;
  listClassName?: string;
  issues: readonly EditTimelineIssue[];
  labels: ReadonlyMap<string, string>;
  onSelectClip: (clipId: string) => void;
}

export function IssueList({ title, listClassName, issues, labels, onSelectClip }: IssueListProps) {
  const { t, i18n } = useTranslation("dashboard");
  const headingId = useId();
  return (
    <section aria-labelledby={headingId}>
      <h3
        id={headingId}
        tabIndex={-1}
        className="mb-2 rounded-sm text-sm font-medium text-foreground focus-ring"
      >
        {title ?? t("edit_view_issues_title", { count: issues.length })}
      </h3>
      {issues.length === 0 ? (
        <p className="text-xs text-muted-foreground">{t("edit_view_issues_none")}</p>
      ) : (
        <ul className={cn("space-y-2", listClassName)}>
          {issues.map((issue) => {
            const clipId = issue.clip_ids.find((id) => labels.has(id));
            const params = {
              ...issue.params,
              clip: formatNameList(issue.clip_ids.map((id) => labels.get(id) ?? t("common:deleted")), i18n.language),
              unit: issue.unit_id ?? "",
            };
            const cause = typeof issue.params.cause === "string" ? `_${issue.params.cause}` : "";
            const text = t(`edit_view_issue_${issue.code}${cause}`, {
              ...params,
              defaultValue: t("edit_view_issue_other", params),
            });
            const dot = <span aria-hidden className={cn("mt-1.5 size-1.5 shrink-0 rounded-full", ISSUE_DOT[issue.code] ?? "bg-muted-foreground")} />;
            return (
              <li key={JSON.stringify([issue.code, cause, issue.unit_id, issue.clip_ids])}>
                {clipId ? (
                  <IssueButton onClick={() => onSelectClip(clipId)}>{dot}{text}</IssueButton>
                ) : (
                  <p className="flex items-start gap-2 px-1.5 py-1 text-xs text-subtle-foreground">
                    {dot}
                    {text}
                  </p>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
