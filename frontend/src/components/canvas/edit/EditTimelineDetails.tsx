import { useTranslation } from "react-i18next";

import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import type { EditClip } from "@/types/edit-timeline";


import { formatClock, formatSeconds, unitPositionLabel } from "./timeline-view";


function ClipTransitionValue({ transition }: { transition: EditClip["transition_to_next"] }) {
  const { t } = useTranslation("dashboard");
  if (!transition) return t("edit_view_transition_none");

  const showHint = transition.duration > 0 && transition.type !== "cut" && transition.type !== "none";
  return (
    <>
      {t("edit_view_transition_value", {
        type: t(`edit_transition_${transition.type}`, { defaultValue: transition.type }),
        duration: formatSeconds(transition.duration),
      })}
      {showHint && (
        <span className="block text-muted-foreground">{t("edit_view_transition_export_hint")}</span>
      )}
    </>
  );
}

interface ClipInspectorProps {
  projectName: string;
  clip: EditClip | undefined;
  thumbnail: string | undefined;
  positions: ReadonlyMap<string, number>;
}

export function ClipInspector({ projectName, clip, thumbnail, positions }: ClipInspectorProps) {
  const { t } = useTranslation("dashboard");
  const thumbnailFp = useProjectsStore((s) => (thumbnail ? s.getAssetFingerprint(thumbnail) : null));
  if (!clip) {
    return <p className="text-sm text-muted-foreground">{t("edit_view_inspector_empty")}</p>;
  }
  const deleted = clip.status === "unit_deleted";
  const sourceLength = clip.source_duration ?? null;
  const trimText = (trim: NonNullable<EditClip["trim"]>) =>
    t("edit_view_trim_value", { in: formatSeconds(trim.source_in), out: formatSeconds(trim.source_out) });
  return (
    <div className="flex flex-col gap-3" data-testid="edit-clip-inspector">
      {thumbnail && (
        <img
          src={API.getFileUrl(projectName, thumbnail, thumbnailFp, { width: 320 })}
          alt=""
          decoding="async"
          className="aspect-video w-32 shrink-0 rounded-sm bg-black object-contain"
        />
      )}
      <div className="min-w-0 flex-1">
        <h3 className="text-sm font-medium text-foreground">
          {clip.id} <span className="text-muted-foreground">· {unitPositionLabel(positions, clip.unit_id, t)}</span>
        </h3>
        <dl className="mt-1.5 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs tabular-nums">
          <dt className="text-muted-foreground">{t("edit_view_field_position")}</dt>
          <dd className={deleted ? "text-destructive" : "text-subtle-foreground"}>
            {deleted && t("edit_view_position_deleted")}
            {t("edit_view_position_value", {
              start: formatClock(clip.start),
              end: formatClock(clip.start + clip.duration),
              duration: formatSeconds(clip.duration),
            })}
          </dd>
          {!deleted && (
            <>
              <dt className="text-muted-foreground">{t("edit_view_field_trim")}</dt>
              <dd className="text-subtle-foreground">
                {clip.trim ? trimText(clip.trim) : t("edit_view_range_unknown")}
                {sourceLength !== null && t("edit_view_source_length", { duration: formatSeconds(sourceLength) })}
                {clip.status === "video_short" && <span className="ml-1.5 text-warn">{t("edit_view_video_short_note")}</span>}
                {clip.status === "video_missing" && (
                  <span className="ml-1.5 text-muted-foreground">{t("edit_view_video_missing_note")}</span>
                )}
              </dd>
              {clip.hold > 0 && (
                <>
                  <dt className="text-muted-foreground">{t("edit_view_field_hold")}</dt>
                  <dd className="text-subtle-foreground">{t("edit_view_hold_value", { duration: formatSeconds(clip.hold) })}</dd>
                </>
              )}
              <dt className="text-muted-foreground">{t("edit_view_field_transition")}</dt>
              <dd className="text-subtle-foreground">
                <ClipTransitionValue transition={clip.transition_to_next} />
              </dd>
            </>
          )}
          {clip.reason && (
            <>
              <dt className="text-muted-foreground">{t("edit_view_field_reason")}</dt>
              <dd className="whitespace-pre-wrap break-words text-subtle-foreground">{clip.reason}</dd>
            </>
          )}
        </dl>
      </div>
    </div>
  );
}
