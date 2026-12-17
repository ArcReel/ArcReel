import { Check } from "lucide-react";
import { useTranslation } from "react-i18next";

import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { SegmentedControl } from "@/components/ui/segmented-control";
import {
  setStudioGlassPreference,
  STUDIO_GLASS_PREFERENCES,
  useStudioGlassPreference,
  useStudioGlassReduced,
  type StudioGlassAspect,
} from "@/studio-glass";
import { isThemePreference, setThemePreference, THEME_PREFERENCES, useThemePreference } from "@/theme";
import { SettingCard, SettingRow, SettingsPageHeader } from "./SettingRows";

/** 外观：主题只在这里修改；减少透明度与减弱动态作用于新工作台。都是本机偏好。 */
export function AppearanceSettingsView() {
  const { t } = useTranslation("dashboard");
  const theme = useThemePreference();

  return (
    <div className="flex flex-col gap-6">
      <SettingsPageHeader title={t("settings_nav_appearance")} description={t("settings_appearance_desc")} />
      <SettingCard title={t("settings_theme")}>
        <div className="p-3">
          <RadioGroup
            aria-label={t("settings_theme")}
            value={theme}
            onValueChange={(value) => {
              if (isThemePreference(value)) setThemePreference(value);
            }}
            className="grid-cols-1 gap-3 @md/page:grid-cols-3"
          >
            {THEME_PREFERENCES.map((value) => (
              // eslint-disable-next-line jsx-a11y/label-has-associated-control -- 内嵌的 Base UI RadioGroupItem 提供单选控件与表单输入。
              <label
                key={value}
                className="relative flex min-w-0 cursor-pointer flex-col gap-3 rounded-xl p-2 ring-1 ring-border transition-colors hover:bg-muted/50 has-data-checked:ring-2 has-data-checked:ring-primary has-focus-visible:outline-2 has-focus-visible:outline-offset-4 has-focus-visible:outline-ring"
              >
                <RadioGroupItem value={value} className="absolute sr-only" />
                <ThemePreview theme={value} />
                <span className="flex min-w-0 flex-col gap-1 px-1 pb-1">
                  <span className="flex items-center justify-between gap-2 text-sm font-medium">
                    {t(`settings_theme_${value}`)}
                    {theme === value && (
                      <span aria-hidden className="grid size-5 shrink-0 place-items-center rounded-full bg-primary text-primary-foreground">
                        <Check className="size-3.5" />
                      </span>
                    )}
                  </span>
                  <span className="text-xs text-muted-foreground">{t(`settings_theme_${value}_hint`)}</span>
                </span>
              </label>
            ))}
          </RadioGroup>
        </div>
      </SettingCard>
      <SettingCard title={t("settings_appearance_material")}>
        <ReducePreferenceRow
          aspect="transparency"
          label={t("studio_glass_transparency")}
          description={t("settings_appearance_transparency_desc")}
        />
        <ReducePreferenceRow aspect="motion" label={t("studio_glass_motion")} description={t("settings_appearance_motion_desc")} />
      </SettingCard>
    </div>
  );
}

function ReducePreferenceRow({ aspect, label, description }: { aspect: StudioGlassAspect; label: string; description: string }) {
  const { t } = useTranslation("dashboard");
  const preference = useStudioGlassPreference(aspect);
  const reduced = useStudioGlassReduced(aspect);
  const items = STUDIO_GLASS_PREFERENCES.map((value) => ({ value, label: t(`studio_glass_pref_${value}`) }));
  return (
    <SettingRow
      label={
        <span className="text-sm font-medium">
          {label}
        </span>
      }
      description={<>{description} <span role="status" className="font-medium whitespace-nowrap text-primary">
        {t(reduced ? "studio_glass_effective_reduce" : "studio_glass_effective_full")}
      </span></>}
    >
      <div className="max-w-full overflow-x-auto p-1">
        <SegmentedControl
          label={label}
          options={items}
          value={preference}
          onChange={(value) => setStudioGlassPreference(aspect, value)}
        />
      </div>
    </SettingRow>
  );
}

/** 系统模式在同一个窗口的中线切换两套配色。 */
function ThemePreview({ theme }: { theme: (typeof THEME_PREFERENCES)[number] }) {
  return (
    <svg aria-hidden viewBox="0 0 180 100" className="w-full rounded-lg">
      {(["light", "dark"] as const).map((mode) => {
        if (theme !== "system" && theme !== mode) return null;
        const dark = mode === "dark";
        const accent = dark ? "var(--sg-brand-dark)" : "var(--sg-brand-light)";
        const start = theme === "system" && dark ? 90 : 0;
        const width = theme === "system" ? 90 : 180;
        return (
          <svg key={mode} x={start} width={width} height="100" viewBox={`${start} 0 ${width} 100`} overflow="hidden">
            <rect width="180" height="100" fill={dark ? "#0c0d10" : "#e9ecef"} />
            <g fill={dark ? "#23262d" : "#fff"}>
              <rect x="7" y="7" width="40" height="86" rx="6" />
              <rect x="53" y="7" width="120" height="18" rx="6" />
              <rect x="53" y="31" width="120" height="62" rx="6" />
            </g>
            <rect x="13" y="24" width="28" height="7" rx="3" fill={accent} />
            <rect x="62" y="13" width="29" height="6" rx="3" fill={accent} />
            <circle cx="162" cy="16" r="4" fill={accent} />
            <g fill={dark ? "#414752" : "#d5d9de"}>
              <rect x="13" y="14" width="19" height="4" rx="2" />
              <rect x="13" y="37" width="24" height="4" rx="2" />
              <rect x="13" y="47" width="17" height="4" rx="2" />
              <rect x="62" y="40" width="43" height="5" rx="2" />
              <rect x="62" y="52" width="102" height="31" rx="4" />
            </g>
          </svg>
        );
      })}
    </svg>
  );
}
