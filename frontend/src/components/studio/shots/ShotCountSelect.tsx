import { useTranslation } from "react-i18next";
import { StudioSelect } from "../shared/StudioSelect";

type CountUnit = "shots_count_images" | "shots_count_videos" | "shots_batch_count_images" | "shots_batch_count_grid" | "shots_batch_count_videos";

export function ShotCountSelect({ unit, count, change, disabled }: {
  unit: CountUnit; count: number; change: (count: number) => void; disabled: boolean;
}) {
  const { t } = useTranslation("dashboard");
  return <StudioSelect label={t("shots_count_label")} value={String(count)} onChange={v => change(Number(v))}
    className="shrink-0 rounded-lg border-border/70 px-2 tabular-nums data-[size=default]:h-7"
    disabled={disabled} options={Array.from({ length: 8 }, (_, i) => ({
      value: String(i + 1), label: t(unit, { count: i + 1 }),
    }))} />;
}
