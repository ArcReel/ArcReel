import type { AssetDialogControl } from "./useAssetDialog";
import { errMsg } from "@/utils/async";
import { useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { Loader2, Wand2 } from "lucide-react";
import { isAssetBusy } from "../model/assetBusyGuard";
import { enqueueImageEdit } from "@/actions/generation";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { useAppStore } from "@/stores/app-store";
import { isResourceBusy, type ImageEditResourceKind } from "@/stores/tasks-store";

interface ImageEditTarget {
  projectName: string;
  resourceType: ImageEditResourceKind;
  scriptFile?: string | null;
  resourceId: string;
  hasImage: boolean;
  busy?: boolean;
}

function isImageEditBusy(projectName: string, resourceType: ImageEditResourceKind, resourceId: string) {
  if (resourceType === "character_view") return isResourceBusy(resourceType, projectName, resourceId);
  if (resourceType === "storyboard") return isResourceBusy("storyboard", projectName, resourceId);
  if (resourceType === "character_derivative" || resourceType === "scene_derivative") {
    return isAssetBusy("derivative_image", resourceType === "scene_derivative" ? "scene" : "character", projectName, resourceId);
  }
  return isAssetBusy("image", resourceType, projectName, resourceId);
}

export function ImageEditDialog({
  projectName,
  resourceType,
  resourceId,
  scriptFile = null,
  hasImage,
  busy = false,
  open,
  onOpenChange,
  onOpenChangeComplete,
}: ImageEditTarget & AssetDialogControl) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [instruction, setInstruction] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const fieldId = useId();
  const disabled = busy || !hasImage;

  const handleSubmit = async () => {
    const trimmed = instruction.trim();
    if (!trimmed || submitting || disabled) return;
    if (isImageEditBusy(projectName, resourceType, resourceId)) {
      useAppStore.getState().pushToast(t("image_edit_resource_busy"), "error");
      return;
    }
    setSubmitting(true);
    try {
      await enqueueImageEdit(projectName, {
        resourceType,
        resourceId,
        instruction: trimmed,
        scriptFile,
      });
      setInstruction("");
      onOpenChange(false);
    } catch (err) {
      useAppStore.getState().pushToast(errMsg(err), "error");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog
      open={open}
      onOpenChangeComplete={onOpenChangeComplete}
      onOpenChange={(next) => {
        if (!next && submitting) return;
        onOpenChange(next);
      }}
    >
      <DialogContent showCloseButton={!submitting}>
        <DialogHeader>
          <DialogTitle>{t(resourceType === "storyboard" ? "shots_image_edit" : "image_edit_modal_title")}</DialogTitle>
          <DialogDescription>{t("image_edit_modal_desc", { name: resourceId })}</DialogDescription>
        </DialogHeader>
        <DialogBody>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={fieldId}>{t("image_edit_instruction_label")}</Label>
            <Textarea
              id={fieldId}
              disabled={submitting}
              value={instruction}
              onChange={(e) => setInstruction(e.target.value)}
              onKeyDown={(e) => {
                if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
                  e.preventDefault();
                  void handleSubmit();
                }
              }}
              rows={3}
              // oxlint-disable-next-line jsx-a11y/no-autofocus -- 对话框打开即聚焦指令输入，符合“点开就写”的心智
              autoFocus
              placeholder={t("image_edit_instruction_placeholder")}
            />
          </div>
        </DialogBody>
        <DialogFooter>
          <DialogClose render={<Button variant="outline" />} disabled={submitting}>
            {t("common:cancel")}
          </DialogClose>
          <Button onClick={() => void handleSubmit()} disabled={submitting || instruction.trim().length === 0 || disabled}>
            {submitting ? <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" /> : <Wand2 aria-hidden data-icon="inline-start" />}
            {submitting ? t("image_edit_submitting") : t("image_edit_submit")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
