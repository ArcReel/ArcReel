import { useTranslation } from "react-i18next";
import type { SourceKind } from "@/types/projects/episodes-view";

export function SourceKindSelect({ value, onChange }: {
  value: SourceKind;
  onChange: (value: SourceKind) => void;
}) {
  const { t } = useTranslation("dashboard");
  return <div role="group" aria-label={t("source_kind")} className="sb-switch">
    {(["novel", "screenplay"] as const).map(kind => (
      <button key={kind} type="button" aria-pressed={value === kind} title={t(`source_kind_${kind}_desc`)}
        onClick={() => onChange(kind)}>{t(`source_kind_${kind}`)}</button>
    ))}
  </div>;
}
