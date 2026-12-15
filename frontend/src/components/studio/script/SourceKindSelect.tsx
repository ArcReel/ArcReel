import { SegmentedControl } from "@/components/ui/segmented-control";
import { useTranslation } from "react-i18next";
import type { SourceKind } from "@/types/projects/episodes-view";

export function SourceKindSelect({ value, onChange }: {
  value: SourceKind;
  onChange: (value: SourceKind) => void;
}) {
  const { t } = useTranslation("dashboard");
  return <SegmentedControl variant="square" label={t("source_kind")} value={value} onChange={onChange}
    options={options.map(kind => ({value: kind, title: t(`source_kind_${kind}_desc`), label: t(`source_kind_${kind}`)}))} />;
}

const options = ["novel", "screenplay"] as const;
