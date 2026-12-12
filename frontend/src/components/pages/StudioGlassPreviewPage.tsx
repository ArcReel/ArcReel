import { useLayoutEffect, useId, useState, type ReactNode } from "react";
import { ArrowLeft, Pause, Play, SkipBack, SkipForward } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { Link } from "wouter";

import { ROUTE_APP_PROJECTS } from "@/app-routes";
import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import {
  isStudioGlassPreference,
  setStudioGlassPreference,
  STUDIO_GLASS_PREFERENCES,
  useStudioGlassPreference,
  useStudioGlassReduced,
  useStudioGlassScope,
  type StudioGlassAspect,
} from "@/studio-glass";
import { isThemePreference, setThemePreference, THEME_PREFERENCES, useThemePreference } from "@/theme";

/** 品牌覆盖演示：与白标部署相同，只在 <html> 上覆盖浅 / 深一对主色；默认值读 css/studio-glass.css。 */
const BRAND_SAMPLE = { light: "#9A520A", dark: "#EFA04C" } as const;
type BrandPair = { light: string; dark: string };

function readBrandPair(): BrandPair {
  const style = getComputedStyle(document.documentElement);
  return {
    light: style.getPropertyValue("--sg-brand-light").trim(),
    dark: style.getPropertyValue("--sg-brand-dark").trim(),
  };
}

function applyBrandPair(pair: BrandPair) {
  const style = document.documentElement.style;
  const restore = (["light", "dark"] as const).map((theme) => {
    const name = `--sg-brand-${theme}`;
    const value = style.getPropertyValue(name);
    const priority = style.getPropertyPriority(name);
    style.setProperty(name, pair[theme]);
    return () => style.setProperty(name, value, priority);
  });
  return () => restore.forEach((reset) => reset());
}

export function StudioGlassPreviewPage() {
  useStudioGlassScope();
  const { t } = useTranslation("dashboard");
  const reduceMotion = useStudioGlassReduced("motion");

  return (
    <div className="relative flex h-dvh flex-col overflow-y-auto surface-canvas @container">
      <header className="sticky top-2 z-sticky mx-2 mt-2 flex items-center gap-3 rounded-2xl px-3 py-2 glass-surface">
        <Link href={`~${ROUTE_APP_PROJECTS}`} className={buttonVariants({ variant: "ghost", size: "icon" })} aria-label={t("studio_glass_back")}>
          <ArrowLeft aria-hidden />
        </Link>
        <BrandLogo animated={!reduceMotion} />
        <div className="flex min-w-0 flex-col">
          <h1 className="truncate text-sm font-semibold">{t("studio_glass_title")}</h1>
          <p className="truncate text-xs text-muted-foreground">{t("studio_glass_desc")}</p>
        </div>
      </header>

      <main className="p-2">
        <div className="grid gap-2 @4xl:grid-cols-[minmax(0,22rem)_minmax(0,1fr)]">
          <AppearancePanel />
          <StagePanel />
          <MaterialsPanel />
          <BrandPanel />
        </div>
      </main>
    </div>
  );
}

function BrandLogo({ animated }: { animated: boolean }) {
  const suffix = animated ? "-animated" : "";
  return (
    <>
      <img src={`/logo${suffix}-light.svg`} alt="" aria-hidden className="size-7 dark:hidden" />
      <img src={`/logo${suffix}.svg`} alt="" aria-hidden className="hidden size-7 dark:block" />
    </>
  );
}

function Island({ title, className, children }: { title: string; className?: string; children: ReactNode }) {
  return (
    <section className={cn("flex flex-col gap-4 p-5 surface-island", className)}>
      <h2 className="text-base font-semibold">{title}</h2>
      {children}
    </section>
  );
}

function AppearancePanel() {
  const { t } = useTranslation("dashboard");
  const theme = useThemePreference();
  const themeItems = THEME_PREFERENCES.map((value) => ({ value, label: t(`settings_theme_${value}`) }));
  return (
    <Island title={t("studio_glass_appearance")}>
      <PreferenceRow
        label={t("settings_theme")}
        items={themeItems}
        value={theme}
        onChange={(value) => {
          if (isThemePreference(value)) setThemePreference(value);
        }}
      />
      <AccessibilityRow aspect="transparency" label={t("studio_glass_transparency")} />
      <AccessibilityRow aspect="motion" label={t("studio_glass_motion")} />
    </Island>
  );
}

function AccessibilityRow({ aspect, label }: { aspect: StudioGlassAspect; label: string }) {
  const { t } = useTranslation("dashboard");
  const preference = useStudioGlassPreference(aspect);
  const reduced = useStudioGlassReduced(aspect);
  const items = STUDIO_GLASS_PREFERENCES.map((value) => ({ value, label: t(`studio_glass_pref_${value}`) }));
  return (
    <PreferenceRow
      label={label}
      hint={t(reduced ? "studio_glass_effective_reduce" : "studio_glass_effective_full")}
      items={items}
      value={preference}
      onChange={(value) => {
        if (isStudioGlassPreference(value)) setStudioGlassPreference(aspect, value);
      }}
    />
  );
}

function PreferenceRow({
  label,
  hint,
  items,
  value,
  onChange,
}: {
  label: string;
  hint?: string;
  items: { value: string; label: string }[];
  value: string;
  onChange: (value: unknown) => void;
}) {
  const labelId = useId();
  return (
    <div className="flex items-center justify-between gap-4">
      <div className="flex min-w-0 flex-col gap-0.5">
        <span id={labelId} className="text-sm font-medium">{label}</span>
        {hint && <span className="text-xs text-muted-foreground">{hint}</span>}
      </div>
      <Select items={items} value={value} onValueChange={onChange}>
        <SelectTrigger aria-labelledby={labelId} className="w-36 shrink-0">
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
    </div>
  );
}

function StagePanel() {
  const { t } = useTranslation("dashboard");
  const [playing, setPlaying] = useState(false);
  return (
    <section className="relative isolate flex min-h-80 flex-col justify-end overflow-hidden rounded-3xl surface-media @4xl:row-span-2">
      <img src="/style-thumbnails/live_cinema.png" alt="" className="absolute inset-0 size-full object-cover" />
      <span className="absolute top-3 left-3 rounded-lg px-2 py-1 text-xs font-medium glass-media num">E1S06 · 00:12</span>
      <div className="mx-auto mb-4 flex items-center gap-1 rounded-2xl p-1.5 glass-surface" role="toolbar" aria-label={t("studio_glass_dock")}>
        <Button variant="ghost" size="icon" aria-label={t("studio_glass_dock_prev")}>
          <SkipBack aria-hidden />
        </Button>
        <Button size="icon" aria-label={t(playing ? "studio_glass_dock_pause" : "studio_glass_dock_play")} onClick={() => setPlaying((p) => !p)}>
          {playing ? <Pause aria-hidden /> : <Play aria-hidden />}
        </Button>
        <Button variant="ghost" size="icon" aria-label={t("studio_glass_dock_next")}>
          <SkipForward aria-hidden />
        </Button>
      </div>
    </section>
  );
}

function MaterialsPanel() {
  const { t } = useTranslation("dashboard");
  return (
    <Island title={t("studio_glass_materials")}>
      <div className="flex flex-col gap-1 p-4 surface-well">
        <span className="text-sm font-medium">{t("studio_glass_island_title")}</span>
        <p className="text-sm text-muted-foreground">{t("studio_glass_island_body")}</p>
      </div>
      <div className="flex flex-col gap-1 rounded-xl p-4 glass-surface">
        <span className="text-sm font-medium">{t("studio_glass_glass_title")}</span>
        <p className="text-sm text-muted-foreground">{t("studio_glass_glass_body")}</p>
      </div>
    </Island>
  );
}

function BrandPanel() {
  const { t } = useTranslation("dashboard");
  const [defaults] = useState(readBrandPair);
  const [override, setOverride] = useState<BrandPair | null>(null);
  const pair = override ?? defaults;
  const [fillOnly, setFillOnly] = useState(true);
  const lightId = useId();
  const darkId = useId();

  useLayoutEffect(() => {
    if (override) return applyBrandPair(override);
  }, [override]);

  return (
    <Island title={t("studio_glass_brand")} className="@4xl:col-span-2">
      <p className="text-sm text-muted-foreground">{t("studio_glass_brand_desc")}</p>
      <div className="flex flex-wrap items-end gap-4">
        <label htmlFor={lightId} className="flex flex-col gap-1 text-xs text-muted-foreground">
          {t("studio_glass_brand_light")}
          <input id={lightId} type="color" value={pair.light} className="h-8 w-16 rounded-md border border-border bg-transparent" onChange={(e) => setOverride({ ...pair, light: e.target.value })} />
        </label>
        <label htmlFor={darkId} className="flex flex-col gap-1 text-xs text-muted-foreground">
          {t("studio_glass_brand_dark")}
          <input id={darkId} type="color" value={pair.dark} className="h-8 w-16 rounded-md border border-border bg-transparent" onChange={(e) => setOverride({ ...pair, dark: e.target.value })} />
        </label>
        <Button variant="outline" onClick={() => setOverride(BRAND_SAMPLE)}>{t("studio_glass_brand_sample")}</Button>
        <Button variant="ghost" onClick={() => setOverride(null)}>{t("studio_glass_brand_reset")}</Button>
      </div>
      <div className="flex flex-wrap items-center gap-3 rounded-xl p-4 surface-well">
        <Button>{t("studio_glass_sample_generate")}</Button>
        <Button variant="outline">{t("studio_glass_sample_agent")}</Button>
        <Badge>{t("studio_glass_sample_ready")}</Badge>
        <label className="flex items-center gap-2 text-sm">
          <Switch checked={fillOnly} onCheckedChange={setFillOnly} />
          {t("studio_glass_sample_fill_only")}
        </label>
        <Input className="w-56" placeholder={t("studio_glass_sample_placeholder")} aria-label={t("studio_glass_sample_placeholder")} />
        <Progress value={62} className="w-full" aria-label={t("studio_glass_sample_progress")} />
      </div>
    </Island>
  );
}
