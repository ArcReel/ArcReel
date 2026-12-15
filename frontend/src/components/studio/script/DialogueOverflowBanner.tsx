import { useState } from "react";
import { useTranslation } from "react-i18next";
import { X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useModelCapabilities } from "@/hooks/useModelCapabilities";
import { useStudio } from "../studio-context";
import { ShotPresence } from "../shots/ShotPresence";
import type { Shot } from "./content";

export type DefaultTiers = { tiers: number[] | null; loading: boolean; checkVideo: boolean };

export function extensionTier(seconds: number, tiers: number[] | null) {
  if (!tiers) return Math.ceil(seconds);
  return tiers.filter(tier => tier >= seconds).sort((a, b) => a - b)[0] ?? null;
}

export function DialogueOverflowBanner({ value, seconds, reference, first, defaults, patch, split }: {
  value: Shot; seconds: number; reference: boolean; first: boolean; defaults: DefaultTiers;
  patch: (fields: Shot) => void; split?: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const end = first && !!value.end_frame_image;
  const override = !!value.video_model || (end && defaults.checkVideo);
  const own = useModelCapabilities({
    projectName: location.project, videoBackend: value.video_model, usesReferenceImages: reference,
    usesEndFrame: end, enabled: override,
  });
  const caps = override ? own : defaults;
  const tiers = override ? own.supportedDurations ?? own.rawDurations : defaults.tiers;
  const next = extensionTier(seconds, tiers);
  const duration = value.duration_seconds;
  const overflow = seconds > (duration ?? Infinity);
  const [dismissed, dismiss] = useState<Shot>();
  const snap = duration && tiers?.length && !tiers.includes(duration)
    ? tiers.reduce((a, b) => Math.abs(a - duration) <= Math.abs(b - duration) ? a : b) : null;
  return <ShotPresence className="shot-status">
    {dismissed !== value && (overflow || (!duration && seconds > 0) || !!snap) && (
      <div className="sb-overflow my-1 flex flex-wrap items-center gap-1 rounded-lg bg-warn/10 px-2 py-1 text-xs text-warn" role="status">
        <p className={overflow ? "mr-auto text-warn" : "mr-auto text-muted-foreground"}>
          {overflow ? t("script_too_long", { seconds, duration }) : !duration ? t("script_untimed") : t("script_range")}
          {" "}{!next && !caps.loading && t("script_no_tier")}
        </p>
        {overflow || !duration ? <Button size="xs" variant="secondary" disabled={!next || caps.loading}
          onClick={() => patch({ duration_seconds: next })}>
          {t(duration ? "script_extend" : "script_estimate", { count: next ?? seconds })}
        </Button> : snap && <Button size="xs" variant="secondary" onClick={() => patch({ duration_seconds: snap })}>
          {t("script_snap", { count: snap })}
        </Button>}
        {split && <Button size="xs" variant="ghost" onClick={split}>{t("script_split")}</Button>}
        <Button size="icon-xs" variant="ghost" aria-label={t("common:close")} onClick={() => dismiss(value)}><X /></Button>
      </div>
    )}
  </ShotPresence>;
}
