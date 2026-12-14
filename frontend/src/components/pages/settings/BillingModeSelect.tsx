import { useTranslation } from "react-i18next";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import type { BillingMode } from "@/types";

export function BillingModeSelect({ id, value, onChange }: {
  id: string;
  value: BillingMode;
  onChange: (value: BillingMode) => void;
}) {
  const { t } = useTranslation("dashboard");
  const options = [
    { value: "metered", label: t("billing_mode_metered") },
    { value: "subscription", label: t("billing_mode_subscription") },
  ] as const;

  return (
    <Select<BillingMode> items={options} value={value} onValueChange={(next) => next && onChange(next)}>
      <SelectTrigger id={id} className="w-56 max-w-full">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {options.map((option) => <SelectItem key={option.value} value={option.value}>{option.label}</SelectItem>)}
      </SelectContent>
    </Select>
  );
}
