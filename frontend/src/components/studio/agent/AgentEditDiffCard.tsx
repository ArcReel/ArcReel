import { memo, useState } from "react";
import { Crosshair, Undo2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { episodesApi } from "@/api/episodes";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { Button } from "@/components/ui/button";
import { useAssistantStore } from "@/stores/assistant-store";
import { diffWords } from "../shared/word-diff";
import { episodePosition } from "@/utils/episode-display";
import { useStudio, useStudioProject } from "../studio-context";
import type { ScriptReceipt } from "./model/receipts";

const InlineDiff = memo(function InlineDiff({ before, after }: { before: string; after: string }) {
  const { i18n } = useTranslation();
  const parts = diffWords(before, after, i18n.language)?.parts ?? [
    { kind: "delete", text: before }, { kind: "insert", text: after },
  ];
  const row = (side: "insert" | "delete") => {
    const added = side === "insert";
    const Tag = added ? "ins" : "del";
    return <p className="flex gap-2 text-sm leading-relaxed whitespace-pre-wrap wrap-anywhere">
      <span aria-hidden className={added ? "text-good" : "text-destructive"}>{added ? "+" : "−"}</span>
      <span className="min-w-0">{parts.map(({ kind, text }, index) =>
        kind === "same" ? text : kind === side && (
          <Tag key={index} className={added ? "rounded bg-(--sg-ok-soft) text-good no-underline" : "rounded bg-(--sg-err-soft) text-destructive"}>
            {text}
          </Tag>
        ),
      )}</span>
    </p>;
  };
  return <>{before && row("delete")}{after && row("insert")}</>;
});

export function AgentEditDiffCard({ receipt }: { receipt: ScriptReceipt }) {
  const { t } = useTranslation("dashboard");
  const { location: { project }, openFocus } = useStudio();
  const { episode, script, revision, preview, ids } = receipt;
  const position = episodePosition(useStudioProject()?.episodes ?? [], episode) ?? episode;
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
          <span className="truncate">{t("studio_agent_ref_shot", { episode: position, id })}{ids.length > 1 && ` +${ids.length - 1}`}</span>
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
