import { useId } from "react";
import { useTranslation } from "react-i18next";

import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import {
  isStudioGlassPreference,
  setStudioGlassPreference,
  STUDIO_GLASS_PREFERENCES,
  useStudioGlassPreference,
  useStudioGlassReduced,
  type StudioGlassAspect,
} from "@/studio-glass";
import { isThemePreference, setThemePreference, THEME_PREFERENCES, useThemePreference } from "@/theme";
import { SettingCard, SettingRow, SettingsPageHeader } from "./SettingRows";

/** 外观：主题只在这里修改；减少透明度与减弱动态作用于新工作台。都是本机偏好。 */
export function AppearanceSection() {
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
            className="grid-cols-1 @md/page:grid-cols-3"
          >
            {THEME_PREFERENCES.map((value) => (
              // eslint-disable-next-line jsx-a11y/label-has-associated-control -- 控件是嵌套的 RadioGroupItem（Base UI 单选），规则识别不到
              <label
                key={value}
                className="flex cursor-pointer items-start gap-3 rounded-lg border border-border px-3 py-2.5 transition-colors duration-fast hover:bg-muted/50 has-data-checked:border-primary"
              >
                <RadioGroupItem value={value} className="mt-0.5" />
                <span className="flex min-w-0 flex-col gap-0.5">
                  <span className="text-sm font-medium">{t(`settings_theme_${value}`)}</span>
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
  const labelId = useId();
  const preference = useStudioGlassPreference(aspect);
  const reduced = useStudioGlassReduced(aspect);
  const items = STUDIO_GLASS_PREFERENCES.map((value) => ({ value, label: t(`studio_glass_pref_${value}`) }));
  return (
    <SettingRow
      label={
        <span id={labelId} className="text-sm font-medium">
          {label}
        </span>
      }
      description={`${description} ${t(reduced ? "studio_glass_effective_reduce" : "studio_glass_effective_full")}`}
    >
      <Select
        items={items}
        value={preference}
        onValueChange={(value) => {
          if (isStudioGlassPreference(value)) setStudioGlassPreference(aspect, value);
        }}
      >
        <SelectTrigger aria-labelledby={labelId} className="w-36">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {items.map((item) => (
            <SelectItem key={item.value} value={item.value}>
              {item.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </SettingRow>
  );
}
