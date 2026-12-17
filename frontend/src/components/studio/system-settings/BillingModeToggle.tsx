import { useTranslation } from "react-i18next";
import { SegmentedControl } from "@/components/ui/segmented-control";
import type { BillingMode } from "@/types";

export function BillingModeToggle({ value, onChange }: {
  value: BillingMode;
  onChange: (value: BillingMode) => void;
}) {
  const { t } = useTranslation("dashboard");
  const options = [
    { value: "metered", label: t("billing_mode_metered") },
    { value: "subscription", label: t("billing_mode_subscription") },
  ] as const;

  return (
    <div className="max-w-full overflow-x-auto">
      <SegmentedControl label={t("billing_mode_label")} options={options} value={value} onChange={onChange} />
    </div>
  );
}
