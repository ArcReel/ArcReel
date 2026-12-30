import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import type { VideoDraftStatus, VideoStageRole } from "@/types";

export interface DraftBadgeProps {
  stageRole?: VideoStageRole | null;
  draftStatus?: VideoDraftStatus | null;
  draftResolution?: string | null;
  expiresAt?: string | null;
  remainingSeconds?: number | null;
  upgradedFromVersion?: number | null;
  upgradedResolution?: string | null;
  showExpiry?: boolean;
  compact?: boolean;
  className?: string;
}

const WARN_WINDOW_SECONDS = 48 * 3600;

export function isDraftUpgradable(draftStatus?: VideoDraftStatus | null): boolean {
  return draftStatus === "upgradable" || draftStatus === "expiring_soon";
}

export function resolveRemainingSeconds(expiresAt?: string | null, remainingSeconds?: number | null): number | null {
  if (typeof remainingSeconds === "number" && Number.isFinite(remainingSeconds)) {
    return Math.max(0, Math.floor(remainingSeconds));
  }
  if (!expiresAt) return null;
  const parsed = Date.parse(expiresAt);
  if (Number.isNaN(parsed)) return null;
  return Math.max(0, Math.floor((parsed - Date.now()) / 1000));
}

export function formatDraftRemaining(
  t: TFunction<"dashboard">,
  expiresAt?: string | null,
  remainingSeconds?: number | null,
  upgrade = false,
): { text: string; urgent: boolean } | null {
  const seconds = resolveRemainingSeconds(expiresAt, remainingSeconds);
  if (seconds === null) return null;
  if (seconds <= 0) {
    return { text: t("video_draft_expired_short"), urgent: true };
  }
  const urgent = seconds <= WARN_WINDOW_SECONDS;
  if (!urgent) {
    const days = Math.max(1, Math.ceil(seconds / 86400));
    return { text: t(upgrade ? "video_draft_upgrade_days" : "video_draft_remaining_days", { days }), urgent };
  }
  const hours = Math.max(1, Math.ceil(seconds / 3600));
  return { text: t(upgrade ? "video_draft_upgrade_hours" : "video_draft_remaining_hours", { hours }), urgent: true };
}

export function DraftBadge({
  stageRole,
  draftStatus,
  draftResolution,
  expiresAt,
  remainingSeconds,
  upgradedFromVersion,
  upgradedResolution,
  showExpiry = false,
  compact = false,
  className,
}: DraftBadgeProps) {
  const { t } = useTranslation("dashboard");

  if (stageRole === "draft") {
    const expired = draftStatus === "expired" || draftStatus === "invalidated";
    const incompatible = draftStatus === "incompatible";
    const expiry = showExpiry && !expired && !incompatible ? formatDraftRemaining(t, expiresAt, remainingSeconds) : null;
    const urgent = incompatible || draftStatus === "expiring_soon" || Boolean(expiry?.urgent);
    const label = incompatible ? t("video_draft_badge_incompatible") : expired
      ? t(draftStatus === "invalidated" ? "video_draft_badge_invalidated" : "video_draft_badge_expired")
      : draftResolution
        ? t("video_draft_badge_with_res", { resolution: draftResolution })
        : t("video_draft_badge");

    return (
      <span
        data-testid="video-draft-badge"
        className={cn(
          "inline-flex items-center gap-1.5 rounded-full font-medium whitespace-nowrap tabular-nums",
          compact ? "px-1.5 py-0.5 text-[10px]" : "px-2 py-0.5 text-[11px]",
          expired
            ? "bg-destructive/10 text-destructive ring-1 ring-destructive/20"
            : urgent
              ? "bg-warn/12 text-warn ring-1 ring-warn/25"
              : "bg-muted/85 text-foreground/85 ring-1 ring-border/70",
          className,
        )}
      >
        <span
          aria-hidden
          className={cn(
            "size-1.5 shrink-0 rounded-full",
            expired ? "bg-destructive" : urgent ? "bg-warn" : "bg-amber-500",
          )}
        />
        <span>{label}</span>
        {expiry && <span className={cn(urgent ? "opacity-90" : "text-muted-foreground")}>{expiry.text}</span>}
      </span>
    );
  }

  if (stageRole === "final" && upgradedFromVersion != null) {
    const label = upgradedResolution
      ? t("video_upgraded_badge_with_res", { resolution: upgradedResolution, version: upgradedFromVersion })
      : t("video_upgraded_badge", { version: upgradedFromVersion });
    return (
      <span
        data-testid="video-upgraded-badge"
        className={cn(
          "inline-flex items-center gap-1 rounded-full bg-primary/8 font-medium text-primary whitespace-nowrap ring-1 ring-primary/15",
          compact ? "px-1.5 py-0.5 text-[10px]" : "px-2 py-0.5 text-[11px]",
          className,
        )}
      >
        {label}
      </span>
    );
  }

  return null;
}
