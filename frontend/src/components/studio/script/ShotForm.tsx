import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Plus, X } from "lucide-react";
import { episodesApi } from "@/api/episodes";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { useModelCapabilities } from "@/hooks/useModelCapabilities";
import type { Utterance } from "@/types";
import { useStudio } from "../studio-context";
import { shapes, shotAssetFields, type Kind, type Shot } from "./content";

interface DurationProps {
  kind: Kind;
  value: Shot;
  patch: (fields: Shot) => void;
  split?: () => void;
  firstPart: boolean;
}

interface Props extends DurationProps {
  /** 分镜检查器把时长放在底部固定区，正文里不再重复。 */
  duration?: boolean;
}

/** 时长与适配入口：按该镜实际生效的视频模型给出吸附档位，台词超时给出延长，未配模型不拦改稿。 */
export function ShotDuration({ kind, value, patch, split, firstPart }: DurationProps) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const caps = useModelCapabilities({
    projectName: location.project,
    videoBackend: value.video_model ?? null,
    usesReferenceImages: kind === "video_units",
    // 拆镜时只有沿用原镜号的第一段保留尾帧。
    usesEndFrame: firstPart && Boolean(value.end_frame_image),
  });
  const duration = value.duration_seconds;
  const slots = caps.supportedDurations ?? caps.rawDurations;
  const nearest =
    duration && slots?.length && !slots.includes(duration)
      ? slots.reduce((a, b) => (Math.abs(a - duration) <= Math.abs(b - duration) ? a : b))
      : null;
  const estimate = useShotTiming(kind, value);
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-2">
          {t("script_seconds")}
          <Input
            className="w-24"
            type="number"
            value={duration ?? ""}
            onChange={(e) => patch({ duration_seconds: e.target.value === "" ? null : Number(e.target.value) })}
          />
        </label>
        {estimate > (duration ?? 0) && (
          <Button variant="secondary" size="sm" onClick={() => patch({ duration_seconds: estimate })}>
            {t(duration ? "script_extend" : "script_estimate", { count: estimate })}
          </Button>
        )}
        {nearest && (
          <Button variant="secondary" size="sm" onClick={() => patch({ duration_seconds: nearest })}>
            {t("script_snap", { count: nearest })}
          </Button>
        )}
        {split && (
          <Button variant="outline" size="sm" onClick={split}>
            {t("script_split")}
          </Button>
        )}
      </div>
      <p className="text-xs text-muted-foreground">
        {t(nearest ? "script_range" : estimate > (duration ?? Infinity) ? "script_overflow" : "script_rhythm")}
      </p>
    </div>
  );
}

export function useShotTiming(kind: Kind, value: Shot) {
  const { location } = useStudio();
  const { id } = shapes[kind];
  const [estimate, setEstimate] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void episodesApi
        .estimateScriptTiming(location.project, { [kind]: [{ ...value, [id]: "draft" }] }, controller.signal)
        .then((data) => {
          if (!controller.signal.aborted) setEstimate(data.draft ?? 0);
        })
        .catch(() => {
          if (!controller.signal.aborted) setEstimate(0);
        });
    }, 250);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [id, kind, location.project, value]);
  return estimate;
}

export function ShotLines({ kind, value, patch }: Pick<Props, "kind" | "value" | "patch">) {
  const { t } = useTranslation("dashboard");
  const lines = value.utterances ?? [];
  const setLines = (utterances: Utterance[]) => patch({ utterances });
  const updateLine = (index: number, next: Utterance) =>
    setLines(lines.map((line, i) => (index === i ? next : line)));
  return (
    <div className="space-y-2">
      {lines.map((line, i) => (
        <div key={i} className="flex flex-wrap items-center gap-2">
          {line.kind === "dialogue" ? (
            <Input
              className="w-28"
              aria-label={t("script_speaker")}
              placeholder={t("script_speaker")}
              value={line.speaker}
              onChange={(e) => updateLine(i, { ...line, speaker: e.target.value })}
            />
          ) : (
            <span className="text-muted-foreground">{t("script_voiceover")}</span>
          )}
          <Textarea
            className="min-w-36 flex-1"
            aria-label={t("script_line")}
            value={line.text}
            onChange={(e) => updateLine(i, { ...line, text: e.target.value })}
          />
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={t("script_delete_line")}
            onClick={() => setLines(lines.filter((_, index) => index !== i))}
          >
            <X />
          </Button>
        </div>
      ))}
      <div className="flex flex-wrap gap-2">
        <Button
          size="sm"
          variant="outline"
          onClick={() => setLines([...lines, { kind: "dialogue", speaker: "", text: "" }])}
        >
          <Plus />
          {t("script_line")}
        </Button>
        {kind === "scenes" && (
          <Button
            size="sm"
            variant="outline"
            onClick={() => setLines([...lines, { kind: "voiceover", speaker: null, text: "" }])}
          >
            <Plus />
            {t("script_voiceover")}
          </Button>
        )}
      </div>
    </div>
  );
}

export function ShotForm({ kind, value, patch, split, firstPart, duration = true }: Props) {
  const { t } = useTranslation("dashboard");
  const { body, cast } = shapes[kind];
  return (
    <div className="@container space-y-4 text-sm">
      <label className="grid gap-1.5 font-medium">
        {t(`script_${body}`)}
        <Textarea value={value[body] ?? ""} onChange={(e) => patch({ [body]: e.target.value })} />
      </label>
      {cast && <ShotLines kind={kind} value={value} patch={patch} />}
      {duration && <ShotDuration kind={kind} value={value} patch={patch} split={split} firstPart={firstPart} />}
      {cast && (
        <div className="grid gap-3 @sm:grid-cols-2">
          {shotAssetFields(kind).map(({ key: field, label }) => (
            <label key={field} className="grid min-w-0 gap-1">
              {t(label)}
              <NamesInput names={(value[field] as string[] | undefined) ?? []} placeholder={t("script_names")}
                onChange={(names) => patch({ [field]: names })} />
            </label>
          ))}
        </div>
      )}
      {cast &&
        (["image_prompt", "video_prompt"] as const).map((field) => (
          <label key={field} className="grid gap-1">
            {t(`script_${field}`)}
            <Textarea value={value[field] ?? ""} onChange={(e) => patch({ [field]: e.target.value || null })} />
          </label>
        ))}
      {kind === "shots" && (
        <label className="grid gap-1">
          {t("script_section")}
          <Input value={value.section ?? ""} onChange={(e) => patch({ section: e.target.value })} />
        </label>
      )}
      {kind !== "segments" && (
        <ShotExcerpt value={value} patch={patch} />
      )}
    </div>
  );
}

export function ShotExcerpt({ value, patch }: Pick<Props, "value" | "patch">) {
  const { t } = useTranslation("dashboard");
  return (
    <label className="grid gap-1 text-sm">
      {t("script_excerpt")}
      <Textarea value={value.source_text ?? ""} onChange={(e) => patch({ source_text: e.target.value })} />
    </label>
  );
}

const parseNames = (text: string) => text.split(/[,，、]/).map((name) => name.trim()).filter(Boolean);

/**
 * 逗号分隔的名称输入。本地保留作者敲的原文（逗号、空格、输入法组合中的字符），
 * 外部值变化（换镜、放弃、采用最新版、刷新）且与原文解析结果不一致时才改写，不整表重挂、不丢焦点。
 */
export function NamesInput({ names, placeholder, onChange }: { names: string[]; placeholder: string; onChange: (names: string[]) => void }) {
  const joined = names.join(", ");
  const [text, setText] = useState(joined);
  const [seen, setSeen] = useState(joined);
  if (joined !== seen) {
    setSeen(joined);
    if (parseNames(text).join("\n") !== names.join("\n")) setText(joined);
  }
  return (
    <Input value={text} placeholder={placeholder}
      onChange={(event) => {
        setText(event.target.value);
        onChange(parseNames(event.target.value));
      }} />
  );
}
