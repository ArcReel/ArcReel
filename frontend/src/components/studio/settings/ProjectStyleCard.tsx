import { useState } from "react";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { ImageOff, Palette } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { StylePicker } from "./StylePicker";
import { STYLE_TEMPLATES } from "@/data/style-templates";

import type { ProjectStyle } from "./model/project-settings-form";
import { TabHeader } from "./SettingsBlock";

function CurrentStyle({ value: style }: { value: ProjectStyle }) {
  const { t } = useTranslation(["dashboard", "templates"]);
  const template = style.kind === "template" ? STYLE_TEMPLATES.find((tpl) => tpl.id === style.templateId) : undefined;
  const thumbnail = template?.thumbnail ?? (style.kind === "custom" ? style.preview : null);

  let name: string;
  let summary: string;
  if (style.kind === "template") {
    name = t(`templates:name.${style.templateId}`);
    summary = t(`templates:tagline.${style.templateId}`, "");
  } else if (style.kind === "custom") {
    name = t("style_custom");
    summary = style.description || (style.file ? t("style_pending_upload_desc") : "");
  } else {
    name = t("style_not_set");
    summary = t("style_not_set_desc");
  }

  return (
    <div className="flex min-w-0 items-center gap-3">
      <div className="grid h-18 w-13.5 shrink-0 place-items-center overflow-hidden rounded-md border border-border bg-muted">
        {thumbnail ? (
          <img src={thumbnail} alt="" className="size-full object-cover" />
        ) : style.kind === "custom" ? (
          <Palette aria-hidden className="size-5 text-muted-foreground" />
        ) : (
          <ImageOff aria-hidden className="size-4 text-muted-foreground" />
        )}
      </div>
      <div className="flex min-w-0 flex-col gap-0.5">
        <TruncatedText text={name} className="text-sm font-medium text-foreground" />
        {summary && (
          <p className="line-clamp-2 max-w-[40em] text-sm text-balance wrap-anywhere whitespace-pre-line text-muted-foreground">
            {summary}
          </p>
        )}
      </div>
    </div>
  );
}

export function ProjectStyleCard({ value: style, onChange }: { value: ProjectStyle; onChange: (next: ProjectStyle) => void }) {
  const { t } = useTranslation("dashboard");
  const [mode, setMode] = useState<"template" | "custom">(style.kind === "custom" ? "custom" : "template");

  const compact = mode === "custom" && style.kind === "custom";

  return (
    <div className="flex flex-col gap-3">
      <TabHeader title={t("project_settings_tab_style")} />
      <section className={cn("surface-island flex items-center justify-between gap-3 px-5", compact ? "py-3" : "py-5")}>
        {compact ? (
          <div className="flex min-w-0 items-center gap-2">
            <Palette aria-hidden className="size-4 shrink-0 text-muted-foreground" />
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <span className="text-sm font-medium">{t("style_custom_active")}</span>
              <Badge variant="secondary">
                {t(style.file ? "style_pending_image" : style.preview ? "style_with_image" : "style_text_only")}
              </Badge>
            </div>
          </div>
        ) : <CurrentStyle value={style} />}
        {style.kind !== "none" && (
          <Button variant="ghost" size="sm" onClick={() => onChange({ kind: "none" })}>{t("style_clear")}</Button>
        )}
      </section>
      <section className="surface-island @container flex flex-col gap-4 p-5">
        <SegmentedControl
          className="max-w-full self-start overflow-x-auto"
          label={t("project_settings_tab_style")}
          value={mode}
          onChange={setMode}
          options={[
            { value: "template", label: t("style_templates") },
            { value: "custom", label: t("style_custom") },
          ]}
        />
        <StylePicker mode={mode} value={style} onChange={onChange} />
      </section>
    </div>
  );
}
