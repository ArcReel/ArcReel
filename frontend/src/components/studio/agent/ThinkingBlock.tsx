import { Brain } from "lucide-react";
import { useTranslation } from "react-i18next";
import { WorkRow } from "./WorkRow";

export function thoughtPreview(text = "") {
  return text.slice(0, 400).replace(/!?\[([^\]]*)\]\([^)]+\)/g, "$1")
    .replace(/^\s*(?:#{1,6}|>|[-+*]|\d+\.)\s+/gm, "")
    .replace(/[`*~]|__/g, "").replace(/\s+/g, " ").trim();
}

export function ThinkingBlock({ thinking, streaming }: { thinking?: string; streaming?: boolean }) {
  const { t } = useTranslation("dashboard");
  if (!thinking?.trim() && !streaming) return null;
  return (
    <WorkRow
      icon={Brain}
      name={t(streaming ? "thinking_streaming" : "thinking_process_label")}
      summary={thoughtPreview(thinking)}
      status={streaming ? "running" : "ok"}
      shimmer={streaming}
    >
      {thinking && <p className="text-xs/relaxed whitespace-pre-wrap text-subtle-foreground wrap-anywhere">{thinking}</p>}
    </WorkRow>
  );
}
