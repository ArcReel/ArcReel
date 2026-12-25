import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Check, ImageUp, LoaderCircle, Sparkles, Upload, X } from "lucide-react";
import { cn } from "cn";

import { materialsApi } from "@/api/materials";
import { projectsApi } from "@/api/projects";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import {
  DEFAULT_TEMPLATE_ID, STYLE_TEMPLATES,
  getTemplatesByCategory,
  warmStyleThumbnails,
  type StyleCategory,
} from "@/data/style-templates";

import { useAppStore } from "@/stores/app-store";
import { errMsg } from "@/utils/async";
import { PickerButton } from "../materials/MaterialPickerDialog";
import { useStudio } from "../studio-context";
import type { ProjectStyle } from "./model/project-settings-form";

interface TemplateCardProps {
  thumbnail: string;
  label: string;
  tagline: string;
  isSelected: boolean;
  isDefault: boolean;
  defaultLabel: string;
  onClick: () => void;
}

function TemplateCard({ thumbnail, label, tagline, isSelected, isDefault, defaultLabel, onClick }: TemplateCardProps) {
  const [broken, setBroken] = useState(false);
  const [shown, setShown] = useState(false);
  const reveal = useCallback((img: HTMLImageElement) => {
    void (typeof img.decode === "function" ? img.decode() : Promise.resolve())
      .catch((err: unknown) => {
        // 部分浏览器在图片解码取消或格式受限时拒绝 decode()，回退为直接显现
        console.debug("[style-picker] image decode rejected", err);
      })
      .then(() => setShown(true));
  }, []);
  const imageRef = useCallback(
    (img: HTMLImageElement | null) => {
      if (img?.complete && img.naturalWidth > 0) reveal(img);
    },
    [reveal],
  );
  return (
    <button
      type="button"
      aria-label={label}
      aria-pressed={isSelected}
      onClick={onClick}
      className={cn(
        "group relative aspect-3/4 overflow-hidden rounded-lg bg-muted ring-1 transition-shadow focus-visible:outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
        isSelected ? "ring-2 ring-primary" : "ring-border hover:ring-input",
      )}
    >
      {!shown && !broken && <span aria-hidden className="sg-skeleton-delayed sg-skeleton-pulse absolute inset-0 bg-foreground/5" />}
      {!broken && (
        <img
          ref={imageRef}
          src={thumbnail}
          alt=""
          width={360}
          height={480}
          decoding="async"
          className={cn(
            "size-full object-cover transition-opacity duration-base",
            shown ? "opacity-100" : "opacity-0",
          )}
          onLoad={(event) => reveal(event.currentTarget)}
          onError={() => setBroken(true)}
        />
      )}
      <div className="absolute inset-x-0 bottom-0 bg-linear-to-b from-transparent via-background/85 via-45% to-background px-2 pt-6 pb-1.5 text-left">
        <TruncatedText text={label} focusable={false} className="text-xs font-medium text-foreground" />
        {tagline && <TruncatedText text={tagline} focusable={false} className="text-xs text-subtle-foreground" />}
      </div>
      {isSelected && (
        <span className="absolute top-1.5 right-1.5 grid size-5 place-items-center rounded-full bg-primary text-primary-foreground">
          <Check className="size-3" strokeWidth={3} aria-hidden />
        </span>
      )}
      {isDefault && (
        <Badge variant="secondary" className="absolute top-1.5 left-1.5">
          {defaultLabel}
        </Badge>
      )}
    </button>
  );
}

export function StylePicker({ mode, value, onChange }: { mode: "template" | "custom"; value: ProjectStyle; onChange: (style: ProjectStyle) => void }) {
  const { t } = useTranslation("templates");
  useEffect(warmStyleThumbnails, []);
  const templateId = value.kind === "template" ? value.templateId : null;
  const [activeTab, setActiveTab] = useState<StyleCategory>(() =>
    STYLE_TEMPLATES.find(item => item.id === templateId)?.category ?? "live");

  const templateGrid = (category: StyleCategory) => (
    <div className="@container">
      <div className="grid grid-cols-2 gap-3 @sm:grid-cols-3 @xl:grid-cols-5">
        {getTemplatesByCategory(category).map((tpl) => (
          <TemplateCard
            key={tpl.id}
            thumbnail={tpl.thumbnail}
            label={t(`name.${tpl.id}`)}
            tagline={t(`tagline.${tpl.id}`, "")}
            isSelected={templateId === tpl.id}
            isDefault={tpl.id === DEFAULT_TEMPLATE_ID}
            defaultLabel={t("template_default_badge")}
            onClick={() => onChange({ kind: "template", templateId: tpl.id })}
          />
        ))}
      </div>
    </div>
  );

  if (mode === "custom") return <CustomStyleEditor value={value} onChange={onChange} />;
  return (
    <Tabs value={activeTab} onValueChange={(tab: StyleCategory) => setActiveTab(tab)}>
      <TabsList>
        <TabsTrigger value="live">{t("category.live")}</TabsTrigger>
        <TabsTrigger value="anim">{t("category.anim")}</TabsTrigger>
      </TabsList>

      <TabsContent value="live" className="mt-2">{templateGrid("live")}</TabsContent>
      <TabsContent value="anim" className="mt-2">{templateGrid("anim")}</TabsContent>
    </Tabs>
  );
}

function CustomStyleEditor({ value, onChange }: { value: ProjectStyle; onChange: (style: ProjectStyle) => void }) {
  const { t } = useTranslation(["dashboard", "templates", "assets"]);
  const { location: { project } } = useStudio();
  const referenceId = useId();
  const inputId = useId();
  const [dragging, setDragging] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const custom = value.kind === "custom" ? value : null;
  const description = custom?.description ?? "";
  const preview = custom?.preview ?? null;

  function edit(text: string) {
    onChange(text || preview
      ? { kind: "custom", preview, file: custom?.file ?? null, description: text }
      : { kind: "none" });
  }

  function select(file: File | null) {
    if (file && !/\.(png|jpe?g|webp)$/i.test(file.name)) {
      useAppStore.getState().pushToast(t("mat_invalid"), "error");
      return;
    }
    onChange(file || description
      ? { kind: "custom", file, preview: file ? URL.createObjectURL(file) : null, description }
      : { kind: "none" });
  }

  // 异步下载素材期间描述可能已更新，回写时读取最新回调，避免旧闭包覆盖草稿。
  const latestSelect = useRef<((file: File | null) => void) | null>(null);
  useLayoutEffect(() => {
    latestSelect.current = select;
    return () => { latestSelect.current = null; };
  });

  const chooseFile = () => fileInputRef.current?.click();
  return (
    <div className="grid min-w-0 gap-5 @md:grid-cols-[192px_minmax(0,1fr)] @md:gap-y-2">
      <div
        role="group"
        aria-labelledby={referenceId}
        className="grid w-[192px] max-w-full gap-2 @md:row-span-3 @md:grid-rows-subgrid"
      >
        <span id={referenceId} className="self-center text-sm font-medium">{t("style_reference_image")}</span>
        {preview ? (
          <div className="relative aspect-3/4 w-full overflow-hidden rounded-lg bg-muted ring-1 ring-border">
            <img src={preview} alt={t("style_reference_alt")} className="absolute inset-0 size-full object-cover" />
            <div className="absolute top-2 right-2 flex gap-1 rounded-lg bg-background/95 p-0.5 shadow-sm">
              <Button
                size="icon-sm" variant="ghost" onClick={chooseFile}
                aria-label={t("assets:replace_image_action")} title={t("assets:replace_image_action")}
              >
                <ImageUp aria-hidden />
              </Button>
              <Button
                size="icon-sm" variant="ghost" onClick={() => select(null)}
                aria-label={t("style_remove_image")} title={t("style_remove_image")}
              >
                <X aria-hidden />
              </Button>
            </div>
          </div>
        ) : (
          <button
            type="button"
            aria-label={t("upload_reference")}
            onClick={chooseFile}
            onDragOver={(event) => {
              event.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={(event) => {
              event.preventDefault();
              setDragging(false);
              const file = event.dataTransfer.files[0];
              if (file) select(file);
            }}
            data-dragging={dragging || undefined}
            className="grid aspect-3/4 w-full place-content-center justify-items-center gap-2 rounded-lg border border-dashed border-input bg-muted/40 p-3 transition-colors hover:border-primary/50 hover:bg-primary/5 focus-visible:outline-none focus-visible:ring-3 focus-visible:ring-ring/50 data-dragging:border-primary data-dragging:bg-primary/10 *:pointer-events-none"
          >
            <span className="grid size-10 place-items-center rounded-full bg-primary/10 text-primary">
              <Upload className="size-5" aria-hidden />
            </span>
            <span className="text-sm font-medium">{t("upload_reference")}</span>
            <span className="text-xs text-muted-foreground">{t("templates:supported_formats")}</span>
          </button>
        )}
        <div className="grid self-start">
          <PickerButton
            purpose="style_reference"
            label={t("style_pick_image")}
            projectName={project}
            onPick={async ([item]) => {
              const file = await materialsApi.file(project, item);
              latestSelect.current?.(file);
            }}
          />
          <input
            ref={fileInputRef}
            type="file"
            aria-label={t("templates:upload_reference")}
            accept=".png,.jpg,.jpeg,.webp"
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file) select(file);
              event.target.value = "";
            }}
            className="hidden"
          />
        </div>
      </div>
      <div className="grid min-w-0 grid-cols-[minmax(0,1fr)_fit-content(65%)] gap-2 @md:row-span-3 @md:grid-rows-subgrid">
        <Label htmlFor={inputId} className="min-h-7">{t("style_description")}</Label>
        <Textarea
          id={inputId}
          autoResize={false}
          className="col-span-full row-start-2 min-h-44 @md:h-full @md:max-h-none"
          value={description}
          placeholder={t("style_description_placeholder")}
          onChange={(event) => edit(event.target.value)}
        />
        {preview && !custom?.file && (
          <ExtractStyle key={preview} project={project} description={description} onChange={edit} />
        )}
      </div>
    </div>
  );
}

function ExtractStyle({ project, description, onChange }: {
  project: string;
  description: string;
  onChange: (text: string) => void;
}) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [loading, setLoading] = useState(false);
  const [suggestion, setSuggestion] = useState("");
  const trigger = useRef<HTMLButtonElement>(null);
  // 请求返回时按最新草稿判断。移除或更换图片会卸载本实例，丢弃旧结果。
  const latest = useRef<((text: string) => void) | null>(null);
  useLayoutEffect(() => {
    latest.current = (text) => description.trim() ? setSuggestion(text) : onChange(text);
    return () => { latest.current = null; };
  }, [description, onChange]);

  async function extract() {
    setLoading(true);
    try {
      const result = await projectsApi.describeStyleImage(project);
      latest.current?.(result.style_description);
    } catch (error) {
      useAppStore.getState().pushToast(errMsg(error), "error");
    } finally {
      setLoading(false);
    }
  }

  function dismiss(text?: string) {
    if (text !== undefined) onChange(text);
    setSuggestion("");
    requestAnimationFrame(() => trigger.current?.focus());
  }

  return (
    <>
      <Button
        ref={trigger}
        className="col-start-2 row-start-1 h-auto min-h-7 self-center justify-self-end py-1 whitespace-normal"
        variant="outline"
        size="sm"
        disabled={loading || !!suggestion}
        aria-busy={loading}
        onClick={() => void extract()}
      >
        {loading ? <LoaderCircle data-icon="inline-start" aria-hidden className="motion-safe:animate-spin" />
          : <Sparkles data-icon="inline-start" aria-hidden />}
        {t("extract_style")}
      </Button>
      {suggestion && (
        <Alert className="col-span-full row-start-3 self-start">
          <AlertTitle>{t("style_suggestion")}</AlertTitle>
          <AlertDescription className="max-h-24 overflow-auto wrap-anywhere whitespace-pre-wrap">
            {suggestion}
          </AlertDescription>
          <div className="mt-2 flex flex-wrap gap-2">
            <Button size="sm" variant="outline" onClick={() => dismiss(suggestion)}>{t("common:replace")}</Button>
            <Button size="sm" variant="outline" onClick={() => dismiss([description, suggestion].filter(Boolean).join("\n"))}>
              {t("style_append")}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => dismiss()}>{t("common:cancel")}</Button>
          </div>
        </Alert>
      )}
    </>
  );
}
