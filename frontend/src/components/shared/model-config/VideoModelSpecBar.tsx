import { Mic, Quote, VolumeX } from "lucide-react";
import { cn } from "cn";
import { useTranslation } from "react-i18next";
import { formatDurationsLabel } from "@/utils/duration_format";
import type { VoiceConsistencyTier } from "@/types";

const TIER_ICON: Record<VoiceConsistencyTier, typeof Mic> = {
  native: Mic,
  soft: Quote,
  none: VolumeX,
};

const TIER_CLASS: Record<VoiceConsistencyTier, string> = {
  native: "border-primary/25 bg-primary/10 text-primary",
  soft: "border-border bg-foreground/5 text-muted-foreground",
  none: "border-border bg-foreground/5 text-muted-foreground",
};

export function VoiceConsistencyBadge({ tier, fallback = false }: { tier: VoiceConsistencyTier; fallback?: boolean }) {
  const { t } = useTranslation("dashboard");
  const Icon = TIER_ICON[tier];
  const label = t(`voice_consistency_${tier}_label`);
  const desc = fallback && tier === "soft" ? t("voice_consistency_fallback") : t(`voice_consistency_${tier}_desc`);
  return (
    <span
      role="note"
      title={desc}
      aria-label={`${label}: ${desc}`}
      className={cn(
        "inline-flex w-fit cursor-help items-center gap-1 rounded-sm border px-1.5 py-0.5 text-xs font-medium",
        fallback ? "border-warn/35 bg-warn/10 text-warn" : TIER_CLASS[tier],
      )}
    >
      <Icon className="size-3" aria-hidden />
      {label}
    </span>
  );
}

export interface VideoModelSpecBarProps {
  durations: number[] | null;
  resolutions: string[];
  tier: VoiceConsistencyTier | null;
  voiceFallback?: boolean;
}

export function VideoModelSpecBar({ durations, resolutions, tier, voiceFallback }: VideoModelSpecBarProps) {
  const { t } = useTranslation("dashboard");

  const cells: { label: string; content: React.ReactNode }[] = [
    {
      label: t("video_spec_duration_label"),
      content:
        durations && durations.length > 0 ? (
          <span className="text-xs tabular-nums text-subtle-foreground">
            {formatDurationsLabel(durations)}
          </span>
        ) : (
          <span className="text-xs text-muted-foreground">—</span>
        ),
    },
    {
      label: t("resolution_label"),
      content:
        resolutions.length > 0 ? (
          <span className="text-xs text-subtle-foreground">{resolutions.join(" / ")}</span>
        ) : (
          <span className="text-xs text-muted-foreground">—</span>
        ),
    },
    {
      label: t("video_spec_audio_label"),
      content:
        tier !== null ? (
          <span className="text-xs text-subtle-foreground">
            {t(tier === "none" ? "video_spec_audio_none" : "video_spec_audio_has")}
          </span>
        ) : (
          <span className="text-xs text-muted-foreground">—</span>
        ),
    },
    {
      label: t("voice_consistency_label"),
      content: tier !== null ? <VoiceConsistencyBadge tier={tier} fallback={voiceFallback} /> : <span className="text-xs text-muted-foreground">—</span>,
    },
  ];

  return (
    <div className="@container">
      <div className="grid grid-cols-2 gap-y-3 rounded-md border border-border bg-muted/40 px-3 py-2.5 @md:grid-cols-4 @md:gap-y-0">
        {cells.map((c, i) => (
          <div
            key={c.label}
            className={cn("flex flex-col gap-1 pl-3 first:pl-0", i > 0 && "@md:border-l @md:border-border")}
          >
            <span className="text-xs text-muted-foreground">{c.label}</span>
            {c.content}
          </div>
        ))}
      </div>
    </div>
  );
}
