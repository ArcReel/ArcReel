import { useTranslation } from "react-i18next";
import { LayeredModelFields, type LayeredSubField } from "./LayeredModelFields";
import type { ModelLifecycleNotices } from "./ModelLifecycleNotice";
import { TextReasoningEffortControl } from "./TextReasoningEffortControl";

export interface TextTierValue {
  default: string;
  simple: string;
  complex: string;
  simpleReasoningEffort?: string;
  complexReasoningEffort?: string;
}

const SUB_TIERS = [
  {
    key: "simple",
    reasoningKey: "simpleReasoningEffort",
    labelKey: "text_tier_simple_label",
    captionKey: "text_tier_simple_caption",
  },
  {
    key: "complex",
    reasoningKey: "complexReasoningEffort",
    labelKey: "text_tier_complex_label",
    captionKey: "text_tier_complex_caption",
  },
] as const;

export interface TextTierFieldsProps {
  value: TextTierValue;
  onChange: (next: TextTierValue) => void;
  options: string[];
  providerNames: Record<string, string>;
  modelNames?: Record<string, string>;
  defaultLabel: string;
  defaultHint?: string;
  fallbacks?: Partial<TextTierValue>;
  auto?: string | null;
  showTiers?: boolean;
  lifecycle?: ModelLifecycleNotices;
  reasoningMode?: "global" | "project";
  inheritedReasoning?: {
    simple?: string;
    complex?: string;
  };
  planRiskProviders?: ReadonlySet<string>;
}

function providerIdFromBackend(backend: string | null | undefined): string | null {
  if (!backend) return null;
  const slash = backend.indexOf("/");
  return slash === -1 ? backend : backend.slice(0, slash);
}

export function TextTierFields({
  value,
  onChange,
  options,
  providerNames,
  modelNames,
  defaultLabel,
  defaultHint,
  fallbacks,
  auto,
  showTiers = true,
  lifecycle,
  reasoningMode,
  inheritedReasoning,
  planRiskProviders,
}: TextTierFieldsProps) {
  const { t } = useTranslation("templates");

  const activeTextBackends = [
    value.default || fallbacks?.default || auto || "",
    ...(showTiers
      ? [
          value.simple || fallbacks?.simple || auto || "",
          value.complex || fallbacks?.complex || auto || "",
        ]
      : []),
  ];
  const hasPlanRisk = Boolean(
    planRiskProviders &&
      planRiskProviders.size > 0 &&
      activeTextBackends.some((backend) => {
        const providerId = providerIdFromBackend(backend);
        return providerId !== null && planRiskProviders.has(providerId);
      }),
  );

  const subFields: LayeredSubField[] = SUB_TIERS.map(({ key, reasoningKey, labelKey, captionKey }) => {
    const effortValue = value[reasoningKey] ?? "";
    const effectiveBackend = value[key] || fallbacks?.[key] || auto || "";
    const label = t(labelKey);
    return {
      key,
      label,
      caption: t(captionKey),
      value: value[key],
      options,
      effective: fallbacks?.[key] || undefined,
      auto,
      configured: Boolean(effortValue),
      extra: reasoningMode ? (
        <TextReasoningEffortControl
          mode={reasoningMode}
          tierKey={key}
          tierLabel={label}
          effectiveBackend={effectiveBackend}
          value={effortValue}
          inheritedValue={inheritedReasoning?.[key] ?? ""}
          onChange={(nextEffort) => onChange({ ...value, [reasoningKey]: nextEffort })}
        />
      ) : undefined,
      onChange: (next: string) => onChange({ ...value, [key]: next }),
    };
  });

  return (
    <LayeredModelFields
      defaultLabel={t("text_tier_default_label")}
      defaultValue={value.default}
      defaultOptions={options}
      onDefaultChange={(next) => onChange({ ...value, default: next })}
      emptyLabel={defaultLabel}
      emptyHint={defaultHint}
      defaultEffective={fallbacks?.default || undefined}
      defaultAuto={auto}
      providerNames={providerNames}
      modelNames={modelNames}
      subFields={showTiers ? subFields : undefined}
      lifecycle={lifecycle}
      footnote={
        <div className="flex flex-col gap-1.5 border-t border-border pt-3 text-xs">
          {hasPlanRisk && (
            <p role="note" className="text-warn">
              {t("text_tier_plan_risk_hint")}
            </p>
          )}
          <p className="text-muted-foreground">{t("text_tier_agent_boundary")}</p>
        </div>
      }
    />
  );
}
