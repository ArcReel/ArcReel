import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import type { TtsModelCapabilities } from "@/hooks/useTtsModelCapabilities";

interface Props {
  id: string;
  value: number | null;
  onChange: (next: number | null) => void;
  capabilities: TtsModelCapabilities | null;
  disabled?: boolean;
}

const DEFAULT_SLIDER_BOUNDS: [number, number] = [0.5, 2.0];

export function NarrationSpeedField({ id, value, onChange, capabilities, disabled = false }: Props) {
  const { t } = useTranslation("dashboard");
  if (capabilities?.supportsSpeed === false) return null;

  const bounds = capabilities?.speedBounds ?? null;
  const [sliderMin, sliderMax] = bounds ?? DEFAULT_SLIDER_BOUNDS;
  const sliderValue = value === null ? 1 : Math.min(sliderMax, Math.max(sliderMin, value));
  const hintId = `${id}-hint`;

  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id} className="text-xs font-medium text-muted-foreground">
        {t("narration_speed_label")}
      </Label>
      <div className="flex flex-wrap items-center gap-3">
        <input
          type="range"
          aria-label={t("narration_speed_label")}
          min={sliderMin}
          max={sliderMax}
          step={0.05}
          value={sliderValue}
          disabled={disabled}
          onChange={(e) => {
            const next = Number(e.target.value);
            if (Number.isFinite(next)) onChange(Number(next.toFixed(2)));
          }}
          className="w-44 accent-primary disabled:opacity-50"
        />
        <Input
          id={id}
          type="number"
          min={bounds?.[0] ?? 0.1}
          max={bounds?.[1]}
          step="any"
          placeholder="1.0"
          value={value ?? ""}
          disabled={disabled}
          aria-describedby={hintId}
          className="w-24 tabular-nums"
          onChange={(e) => {
            const raw = e.target.value;
            if (raw === "") {
              onChange(null);
              return;
            }
            const next = Number(raw);
            if (Number.isFinite(next)) onChange(next);
          }}
        />
        {value !== null && (
          <Button type="button" variant="ghost" size="xs" disabled={disabled} onClick={() => onChange(null)}>
            {t("narration_speed_reset")}
          </Button>
        )}
      </div>
      <p id={hintId} className="text-xs text-muted-foreground">
        {bounds
          ? t("narration_speed_range_hint", { min: bounds[0], max: bounds[1] })
          : t("narration_speed_hint")}
      </p>
    </div>
  );
}
