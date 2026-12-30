import { useMemo, useState, type ComponentProps } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { useGenerationEstimate, type EstimateState } from "@/hooks/useGenerationEstimate";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { GenerationEstimateRequest } from "@/types";
import { useStudio } from "../studio-context";

/** 估算返回这些原因时，视频操作改为「需要视频模型」并给出配置入口。 */
export const NEEDS_VIDEO_MODEL = new Set([
  "video_default_model_not_set",
  "reference_capability_unavailable",
  "reference_supported_durations_missing",
  "video_capability_unavailable",
  "video_capability_reference_unavailable",
  "video_supported_durations_missing",
]);

type Durations = Record<string, number>;

/** 只确认估算实际列出的镜头和档位。改稿、换模型、换选区后必须重新核对，确认本身不改稿、不提交。 */
export function useShotEstimate(selection: GenerationEstimateRequest | null, chosen?: string[]) {
  const { location } = useStudio();
  const revision = useProjectsStore((s) => s.projectSnapshotRevisions[location.project]);
  const config = useAppStore((s) => s.capabilitiesRevision);
  const key = JSON.stringify([location.project, revision, config, selection, chosen]);
  const [confirmation, setConfirmation] = useState<{ key: string; seconds?: Durations }>({ key });
  if (confirmation.key !== key) setConfirmation({ key });
  const confirmed = confirmation.key === key ? confirmation.seconds : undefined;
  const request = useMemo(() => confirmed && selection?.action === "video"
    ? { ...selection, confirmed_request_durations: confirmed } : selection, [confirmed, selection]);
  const state = useGenerationEstimate(request);
  const pending: Durations = {};
  if (state?.status === "ready") {
    for (const row of state.estimate.skipped) {
      if (row.request_duration_seconds) pending[row.unit_id] = row.request_duration_seconds;
    }
  }
  const needsConfirmation = Object.keys(pending).length > 0;
  const seconds = needsConfirmation ? pending : confirmed;
  const tiers = seconds && {
    seconds, checked: !needsConfirmation,
    change: (checked: boolean) => setConfirmation({ key, seconds: checked ? { ...confirmed, ...pending } : undefined }),
  };
  return { request, state, tiers };
}

export function ShotSubmitButton({ label, cost, ...props }: ComponentProps<typeof Button> & {
  label: string; cost?: string | null;
}) {
  return <Button {...props} aria-label={cost ? `${label} · ${cost}` : label}>
    <span>{label}</span>
    {cost && <span className="tabular-nums opacity-80"> · {cost}</span>}
  </Button>;
}

export function ShotEstimateFailure({ failure }: { failure: Extract<EstimateState, { status: "failed" }> }) {
  const { t } = useTranslation("dashboard");
  return (
    <span className="flex flex-wrap items-center gap-2 text-xs">
      <span role="alert" className="min-w-0 text-destructive wrap-anywhere">
        {t("cost_estimate_failed", { message: failure.message })}
      </span>
      <Button size="xs" variant="outline" onClick={failure.retry}>{t("common:retry")}</Button>
    </span>
  );
}

export function ShotDurationConfirmation({ tiers, snap }: {
  tiers: NonNullable<ReturnType<typeof useShotEstimate>["tiers"]>;
  snap?: (duration: number) => void;
}) {
  const { t } = useTranslation("dashboard");
  const rows = Object.entries(tiers.seconds);
  return (
    <div className="space-y-1 rounded-xl bg-warn/10 p-2 text-xs">
      <label className="flex cursor-pointer items-start gap-2">
        <Checkbox checked={tiers.checked} onCheckedChange={tiers.change} />
        <span className="min-w-0 wrap-anywhere">{snap
          ? t("shots_confirm_seconds", { seconds: rows[0][1] })
          : t("shots_confirm_batch")}</span>
      </label>
      {snap ? (
        <Button size="xs" variant="ghost" onClick={() => snap(rows[0][1])}>
          {t("script_snap", { count: rows[0][1] })}
        </Button>
      ) : (
        <ul className="relative max-h-20 overflow-y-auto">
          {rows.map(([id, seconds]) => <li key={id}>{id} · {t("reference_duration_seconds", { value: seconds })}</li>)}
        </ul>
      )}
    </div>
  );
}
