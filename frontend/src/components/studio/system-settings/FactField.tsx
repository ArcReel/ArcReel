import { useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import type { CapabilityKey } from "@/types";
import { FieldRow } from "./CustomProviderFieldRow";
import { CapabilityValueEditor } from "./ProviderCapabilityOverrides";

function sameJson(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

export interface FactFieldProps {
  dimension: CapabilityKey;
  value: unknown;
  resolutions: string[];
  onChange: (next: unknown) => void;
  validityKey: string;
  onValidityChange: (key: string, valid: boolean) => void;
  official: ReactNode;
}

export function FactField({
  dimension,
  value,
  resolutions,
  onChange,
  validityKey,
  onValidityChange,
  official,
}: FactFieldProps) {
  const { t } = useTranslation("dashboard");
  const [seen, setSeen] = useState({ value, generation: 0 });
  if (!sameJson(seen.value, value)) setSeen({ value, generation: seen.generation + 1 });
  const generation = seen.generation;

  const label = t(`pm_cap_${dimension}`);
  return (
    <FieldRow label={label} group hint={official}>
      <CapabilityValueEditor
        key={generation}
        dimension={dimension}
        label={label}
        value={value}
        resolutions={resolutions}
        onChange={(next) => {
          setSeen((prev) => ({ ...prev, value: next }));
          onChange(next);
        }}
        onValidityChange={(valid) => onValidityChange(validityKey, valid)}
      />
    </FieldRow>
  );
}
