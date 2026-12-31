import { useTranslation } from "react-i18next";
import { BookOpen, Sparkles } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useAssistantStore } from "@/stores/assistant-store";
import { useStudio } from "../studio-context";
import { useAuthoringRequest } from "../agent/useAuthoringRequest";
import { NEW_SESSION } from "../agent/useStudioSessionRoute";
import { useScript } from "../script/useScriptManuscript";

/** 复用工作台唯一的会话流。只展示可见正文，工具、推理和未发送的输入都不属于故事稿。 */
export function StoryDraftStage() {
  const { t } = useTranslation("dashboard");
  const { location, openSession } = useStudio();
  const { changeView, begin, episode } = useScript();
  const author = useAuthoringRequest({ mode: "story", episodeId: episode });
  // useWorkspaceProjection 在换项目时清空会话。切换会话快照期间不露出上一份稿件。
  const session = useAssistantStore(s => s.currentSessionId);
  const loading = useAssistantStore(s => s.messagesLoading);
  const active = !loading && (!location.session || location.session === session);
  const draft = useAssistantStore(s => s.draftTurn);
  const turns = useAssistantStore(s => s.turns);
  const text = active ? [...turns, draft].flatMap(turn =>
    turn?.type === "assistant" ? turn.content.flatMap(block =>
      block.type === "text" && block.text ? [block.text] : []) : []) : [];

  return <section className="mx-auto max-w-2xl space-y-5 py-6">
    <header className="flex items-center gap-2">
      <h2 className="text-xl font-semibold">{t("story_draft")}</h2>
    </header>
    <div role="log" aria-label={t("story_draft")} className="space-y-5 text-base leading-8 whitespace-pre-wrap">
      {text.map((part, index) => <p key={index}>{part}</p>)}
      {!text.length && <p className="text-muted-foreground">{t("story_draft_hint")}</p>}
      {active && draft && <i className="sb-caret" />}
    </div>
    <div className="flex flex-wrap gap-2 border-t pt-4">
      {text.length > 0 && <Button disabled={author.pending} onClick={() => author.prefill(
        t("idea_to_script", { episode }), t("idea_to_script_session_title", { episode }),
      )}>
        <Sparkles aria-hidden />{t("writing_start")}
      </Button>}
      <Button variant="outline" onClick={() => {
        if (useAssistantStore.getState().sessionConfig?.archived_readonly) openSession(NEW_SESSION);
        else if (location.session) document.querySelector<HTMLTextAreaElement>("[data-agent-composer]")?.focus();
        else openSession(session ?? NEW_SESSION);
      }}>
        <Sparkles aria-hidden />{t("story_draft_polish")}
      </Button>
      <Button variant="outline" onClick={() => changeView("episode")}><BookOpen />{t("source_episode")}</Button>
      <Button variant="ghost" onClick={() => void begin(null)}>{t("script_first")}</Button>
    </div>
  </section>;
}
