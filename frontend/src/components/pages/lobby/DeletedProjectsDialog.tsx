import { useTranslation } from "react-i18next";
import { projectWorkspacePath } from "@/app-routes";
import { Dialog, DialogBody, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DeletedProjectsPanel } from "../settings/DeletedProjectsPanel";

interface DeletedProjectsDialogProps {
  open: boolean;
  onClose: () => void;
}

/** 旧大厅的已删除项目入口，复用全局设置「通用」里的同一面板；随旧大厅一起退役。 */
export function DeletedProjectsDialog({ open, onClose }: DeletedProjectsDialogProps) {
  const { t } = useTranslation("dashboard");
  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent size="lg">
        <DialogHeader>
          <DialogTitle>{t("lobby_deleted_projects")}</DialogTitle>
        </DialogHeader>
        <DialogBody>{open && <DeletedProjectsPanel openHref={projectWorkspacePath} />}</DialogBody>
      </DialogContent>
    </Dialog>
  );
}
