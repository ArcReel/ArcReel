import { useTranslation } from "react-i18next";
import { ResolutionPicker } from "@/components/shared/model-config/ResolutionPicker";
import type { EndpointConstraints } from "@/types";
import { IMAGE_STANDARD_RESOLUTIONS, VIDEO_STANDARD_RESOLUTIONS, resolutionPlaceholder } from "@/utils/providers/provider-models";
import { FieldHint, FieldRow } from "./CustomProviderFieldRow";

interface Props {
  media: "image" | "video";
  constraints: EndpointConstraints | undefined;
  value: string;
  onChange: (resolution: string) => void;
}

export function ModelResolutionField({ media, constraints, value, onChange }: Props) {
  const { t } = useTranslation("dashboard");
  return (
    <FieldRow
      label={t("resolution_label")}
      hint={constraints?.sizeFixed ? <FieldHint>{t("resolution_fixed_hint")}</FieldHint> : undefined}
    >
      <ResolutionPicker
        mode="combobox"
        options={media === "image" ? IMAGE_STANDARD_RESOLUTIONS : VIDEO_STANDARD_RESOLUTIONS}
        value={value || null}
        onChange={(next) => onChange(next ?? "")}
        placeholder={resolutionPlaceholder(constraints, t)}
        aria-label={t("resolution_label")}
        disabled={constraints?.sizeFixed ?? false}
      />
    </FieldRow>
  );
}
