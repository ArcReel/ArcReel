import { useTranslation } from "react-i18next";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ScriptStatus } from "../StageHeader";
import { ShotInspector } from "../shots/ShotInspector";
import { useShotDraftGuard } from "../shots/ShotsStage";
import { ShotReadContext, useShotStageRead } from "../shots/episode-shots";
import { useEditSession } from "./edit-session";

export default function InlinePromptOverlay({ id, open = true, onClosed }: { id: string; open?: boolean; onClosed?: () => void }) {
  const { t } = useTranslation("dashboard");
  const read = useShotStageRead(true);
  const { setPrompt } = useEditSession();
  const confirm = useConfirmLeave();
  useShotDraftGuard(read, open ? id : undefined);
  return <Dialog open={open} onOpenChange={(next) => {
    if (!next) confirm(() => setPrompt(null), { scope: "edit-prompt" });
  }} onOpenChangeComplete={(next) => {
    if (!next) onClosed?.();
  }}>
    <DialogContent size="lg" className="glass-surface h-[min(82dvh,680px)]">
      <DialogHeader><DialogTitle>{t("edit_prompt")} · {id}</DialogTitle></DialogHeader>
      <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
        {read.status === "ready"
          ? <ShotReadContext.Provider value={read}><ShotInspector inlineId={id} /></ShotReadContext.Provider>
          : <ScriptStatus status={read.status} shots={read.shots} retry={read.retry} />}
      </div>
    </DialogContent>
  </Dialog>;
}
