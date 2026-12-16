import { memo, useState } from "react";
import { Crosshair, Undo2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { episodesApi } from "@/api/episodes";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { Button } from "@/components/ui/button";
import { useAssistantStore } from "@/stores/assistant-store";
import { useStudio } from "../studio-context";
import type { ScriptReceipt } from "./model/receipts";

// 优先保留共同词序。限制矩阵大小，超长历史回执退回整段对照。
const InlineDiff = memo(function InlineDiff({ before, after }: { before: string; after: string }) {
  const { i18n } = useTranslation();
  const segmenter = new Intl.Segmenter(i18n.language, { granularity: "word" });
  const words = (text: string) => Array.from(segmenter.segment(text), part => part.segment);
  const a = words(before);
  const b = words(after);
  const matches: [number, number][] = [];
  if (a.length && b.length && a.length * b.length <= 65536) {
    const lengths = Array.from({ length: a.length + 1 }, () => new Uint16Array(b.length + 1));
    for (let i = a.length - 1; i >= 0; i--) {
      for (let j = b.length - 1; j >= 0; j--) {
        lengths[i][j] = a[i] === b[j] ? lengths[i + 1][j + 1] + 1 : Math.max(lengths[i + 1][j], lengths[i][j + 1]);
      }
    }
    for (let i = 0, j = 0; i < a.length && j < b.length;) {
      if (a[i] === b[j]) matches.push([i++, j++]);
      else if (lengths[i + 1][j] > lengths[i][j + 1]) i++;
      else j++;
    }
  }
  const row = (tokens: string[], side: 0 | 1) => {
    const Tag = side ? "ins" : "del";
    const parts = [];
    let start = 0;
    for (const match of [...matches, [a.length, b.length]]) {
      const end = match[side];
      if (end > start) parts.push(
        <Tag key={start} className={side ? "rounded bg-(--sg-ok-soft) text-good no-underline" : "rounded bg-(--sg-err-soft) text-destructive"}>
          {tokens.slice(start, end).join("")}
        </Tag>,
      );
      parts.push(tokens[end]);
      start = end + 1;
    }
    return <p className="flex gap-2 text-sm leading-relaxed whitespace-pre-wrap wrap-anywhere">
      <span aria-hidden className={side ? "text-good" : "text-destructive"}>{side ? "+" : "−"}</span>
      <span className="min-w-0">{parts}</span>
    </p>;
  };
  return <>{before && row(a, 0)}{after && row(b, 1)}</>;
});

export function AgentEditDiffCard({ receipt }: { receipt: ScriptReceipt }) {
  const { t } = useTranslation("dashboard");
  const { location: { project }, openFocus } = useStudio();
  const { episode, script, revision, preview, ids } = receipt;
  const archived = useAssistantStore(s => s.sessionConfig?.archived_readonly);
  const [state, setState] = useState<"idle" | "saving" | "done" | "error">("idle");
  const id = preview?.shot_id ?? ids[0];
  const undo = async () => {
    setState("saving");
    try {
      const result = await episodesApi.editScriptBatch(project, {
        episode, expected_script_file: script, expected_revision: revision,
        operations: [{ op: "undo", revision }],
      });
      if (!result.success) return setState("error");
    } catch {
      setState("error");
      return;
    }
    setState("done");
    await refreshAfterWrite(project, t, { scope: { episodes: [episode], assets: true } });
  };
  return (
    <section className="surface-well my-1 space-y-1.5 rounded-xl p-3 text-sm">
      <div className="flex items-center gap-1">
        {id && <button type="button" className="flex min-w-0 flex-1 items-center gap-2 rounded-md text-left hover:text-primary"
          aria-label={t("agent_approval_locate", { id })} onClick={() => openFocus({ kind: "shot", episode_id: episode, shot_id: id })}>
          {preview?.thumbnail
            ? <img alt="" className="aspect-video w-16 shrink-0 rounded-md object-cover" loading="lazy" src={API.getFileUrl(project, preview.thumbnail, revision, { width: 160 })} />
            : <Crosshair aria-hidden className="size-4 shrink-0" />}
          <span className="truncate">{t("studio_agent_ref_shot", { episode, id })}{ids.length > 1 && ` +${ids.length - 1}`}</span>
        </button>}
        {!archived && <Button size="xs" variant="ghost" disabled={state === "saving" || state === "done"}
          title={t("script_undo", { number: revision })} onClick={() => void undo()}>
          <Undo2 aria-hidden />{t(state === "done" ? "agent_undo_done" : "script_action_undo")}
        </Button>}
      </div>
      {preview && <InlineDiff before={preview.before} after={preview.after} />}
      {state === "error" && <p role="alert" className="text-xs text-destructive">{t("agent_undo_error")}</p>}
    </section>
  );
}
