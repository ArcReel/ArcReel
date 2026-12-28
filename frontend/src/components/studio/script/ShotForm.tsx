import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { episodesApi } from "@/api/episodes";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { useStudio } from "../studio-context";
import { shapes, type Kind, type Shot } from "./content";

interface Props {
  kind: Kind;
  value: Shot;
  patch: (fields: Shot) => void;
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
