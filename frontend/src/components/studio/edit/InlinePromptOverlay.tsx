import { useTranslation } from "react-i18next";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ShotInspector } from "../shots/ShotInspector";
import { useShotDraftGuard } from "../shots/ShotsStage";
import { ShotReadContext, useShotStageRead } from "../shots/episode-shots";
import { useEditSession } from "./edit-session";

export default function InlinePromptOverlay({ id }: { id: string }) {
  const { t } = useTranslation("dashboard");
  const read = useShotStageRead(true);
  const { setPrompt } = useEditSession();
  const confirm = useConfirmLeave();
  useShotDraftGuard(read, id);
  return <Dialog open onOpenChange={(open) => {
    if (!open) confirm(() => setPrompt(null), { scope: "edit-prompt" });
  }}>
    <DialogContent size="lg" className="glass-surface">
      <DialogHeader><DialogTitle>{t("edit_prompt")} · {id}</DialogTitle></DialogHeader>
      <ShotReadContext.Provider value={read}><ShotInspector inlineId={id} /></ShotReadContext.Provider>
    </DialogContent>
  </Dialog>;
}
