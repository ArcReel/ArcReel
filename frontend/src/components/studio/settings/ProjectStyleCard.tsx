import { useAssistantStore } from "@/stores/assistant-store";
import { TRANSCODED_IMAGE_MIME_TYPE, transcodeImageToJpeg } from "@/utils/media/image-transcode";
import { useAuthoringRequest } from "../agent/useAuthoringRequest";
import { useEffect, useRef, useState } from "react";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { useTranslation } from "react-i18next";
import { ImageOff } from "lucide-react";

import { Button } from "@/components/ui/button";
import { StylePicker } from "./StylePicker";
import { STYLE_TEMPLATES } from "@/data/style-templates";

import type { ProjectStyle } from "./model/project-settings-form";
import { TabHeader } from "./SettingsBlock";

function CurrentStyle({ value: style }: { value: ProjectStyle }) {
  const { t } = useTranslation(["dashboard", "templates"]);
  const template = style.kind === "template" ? STYLE_TEMPLATES.find((tpl) => tpl.id === style.templateId) : undefined;
  const thumbnail = template?.thumbnail ?? (style.kind === "image" ? style.preview : null);

  let name: string;
  let summary: string;
  if (style.kind === "template") {
    name = t(`templates:name.${style.templateId}`);
    summary = t(`templates:tagline.${style.templateId}`, "");
  } else if (style.kind === "image") {
    name = t("style_custom");
    summary = style.file ? t("style_pending_upload_desc") : style.description;
  } else {
    name = t("style_not_set");
    summary = t("style_not_set_desc");
  }

  return (
    <div className="flex min-w-0 items-center gap-3">
      <div className="grid h-18 w-13.5 shrink-0 place-items-center overflow-hidden rounded-md border border-border bg-muted">
        {thumbnail ? (
          <img src={thumbnail} alt="" className="size-full object-cover" />
        ) : (
          <ImageOff aria-hidden className="size-4 text-muted-foreground" />
        )}
      </div>
      <div className="flex min-w-0 flex-col gap-0.5">
        <TruncatedText text={name} className="text-sm font-medium text-foreground" />
        {summary && <p className="line-clamp-2 max-w-[40em] text-sm text-muted-foreground">{summary}</p>}
      </div>
    </div>
  );
}

function ExtractStyle({ preview }: { preview: string }) {
  const { t } = useTranslation("dashboard");
  const author = useAuthoringRequest();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);

  async function extract() {
    const controller = new AbortController();
    active.current = controller;
    const session = useAssistantStore.getState().currentSessionId;
    setError("");
    setLoading(true);
    try {
      const response = await fetch(preview, { signal: controller.signal });
      if (!response.ok) throw new Error();
      const blob = await response.blob();
      const image = await transcodeImageToJpeg(new File([blob], "style", { type: blob.type }));
      if (controller.signal.aborted || session !== useAssistantStore.getState().currentSessionId) return;
      if ("failure" in image) throw new Error();
      author.send(t("style_request"), [{ id: "style", mimeType: TRANSCODED_IMAGE_MIME_TYPE, dataUrl: image.dataUrl }]);
    } catch {
      if (!controller.signal.aborted) setError(t("image_unreadable_hint", { name: t("style_reference_image") }));
    } finally {
      setLoading(false);
    }
  }

  return <div>
    <Button variant="outline" disabled={loading || author.pending} onClick={() => void extract()}>{t("extract_style")}</Button>
    {error && <p role="alert">{error}</p>}
  </div>;
}

export function ProjectStyleCard({ value: style, onChange }: { value: ProjectStyle; onChange: (next: ProjectStyle) => void }) {
  const { t } = useTranslation("dashboard");
  const [mode, setMode] = useState<"template" | "image">(style.kind === "image" ? "image" : "template");

  return (
    <div className="flex flex-col gap-3">
      <TabHeader title={t("project_settings_tab_style")} />
      <section className="surface-island flex items-center justify-between gap-4 p-5">
        <CurrentStyle value={style} />
        {style.kind !== "none" && (
          <Button variant="ghost" onClick={() => onChange({ kind: "none" })}>{t("style_clear")}</Button>
        )}
      </section>
      <section className="surface-island flex flex-col gap-4 p-5">
        <SegmentedControl
          className="max-w-full self-start overflow-x-auto"
          label={t("project_settings_tab_style")}
          value={mode}
          onChange={setMode}
          options={[
            { value: "template", label: t("style_templates") },
            { value: "image", label: t("style_reference_image") },
          ]}
        />
        <StylePicker mode={mode} value={style} onChange={onChange} />
        {mode === "image" && style.kind === "image" && !style.file && <ExtractStyle key={style.preview} preview={style.preview} />}
      </section>
    </div>
  );
}
