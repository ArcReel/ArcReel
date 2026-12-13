import { cn } from "cn";
import { useTranslation } from "react-i18next";
import type { EditTimelineIssue, EditTimelineIssueCode } from "@/types/edit-timeline";
import { formatNameList } from "@/utils/list-format";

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
  bgm_missing: "bg-destructive",
};

export const ISSUE_LIST_HEADING_ID = "edit-view-issues-title";

interface IssueListProps {
  issues: readonly EditTimelineIssue[];
  clipIds: ReadonlySet<string>;
  /** 问题文案里镜头的显示名；镜头已删除时返回 null。 */
  unitLabel: (unitId: string) => string | number | null;
  onSelectClip: (clipId: string) => void;
}

export function IssueList({ issues, clipIds, unitLabel, onSelectClip }: IssueListProps) {
  const { t, i18n } = useTranslation("dashboard");
  return (
    <section aria-labelledby={ISSUE_LIST_HEADING_ID}>
      <h3
        id={ISSUE_LIST_HEADING_ID}
        tabIndex={-1}
        className="mb-2 rounded-sm text-sm font-medium text-foreground focus-ring"
      >
        {t("edit_view_issues_title", { count: issues.length })}
      </h3>
      {issues.length === 0 ? (
        <p className="text-xs text-muted-foreground">{t("edit_view_issues_none")}</p>
      ) : (
        <ul className="space-y-1">
          {issues.map((issue, index) => {
            const clipId = issue.clip_ids.find((id) => clipIds.has(id));
            const params = {
              ...issue.params,
              clip: formatNameList(issue.clip_ids, i18n.language),
              unit: issue.unit_id ? (unitLabel(issue.unit_id) ?? t("common:deleted")) : "",
              code: issue.code,
            };
            const cause = typeof issue.params.cause === "string" ? `_${issue.params.cause}` : "";
            const text = t(`edit_view_issue_${issue.code}${cause}`, {
              ...params,
              defaultValue: t("edit_view_issue_other", params),
            });
            const dot = <span aria-hidden className={cn("mt-1.5 size-1.5 shrink-0 rounded-full", ISSUE_DOT[issue.code] ?? "bg-muted-foreground")} />;
            return (
              // react-doctor-disable-next-line react-doctor/no-array-index-as-key -- issue 由服务端按修订整表算出、没有 ID，同一 code 可重复出现；行内无状态，位置即身份
              <li key={`${issue.code}-${index}`}>
                {clipId ? (
                  <button
                    type="button"
                    onClick={() => onSelectClip(clipId)}
                    className="focus-ring flex w-full items-start gap-2 rounded-sm px-1.5 py-1 text-left text-xs text-subtle-foreground hover:bg-muted"
                  >
                    {dot}
                    {text}
                  </button>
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
