import { useId, useState, type FormEvent } from "react";
import { Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { ConfirmDeleteDialog, useRetainedValue } from "@/components/shared/ConfirmDeleteDialog";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { errMsg } from "@/utils/async";
import { getProjectDisplayName } from "@/utils/projects/project-display";
import type { ProjectSummary } from "@/types";
import type { ProjectOperation } from "./LobbyProjectCard";

interface ProjectDialogProps {
  operation?: ProjectOperation;
  onStart: (name: string) => boolean;
  onFinish: (name: string) => void;
  project: ProjectSummary | null;
  onClose: () => void;
  onDone: () => Promise<void>;
}

function useShownProject(project: ProjectSummary | null, onOpen: (project: ProjectSummary) => void) {
  const [prev, setPrev] = useState<ProjectSummary | null>(null);
  const [shown, setShown] = useState<ProjectSummary | null>(null);
  if (project !== prev) {
    setPrev(project);
    if (project) {
      setShown(project);
      onOpen(project);
    }
  }
  return shown;
}

export function RenameProjectDialog({ project, operation, onStart, onFinish, onClose, onDone }: ProjectDialogProps) {
  const { t } = useTranslation(["dashboard", "common"]);
  const formId = useId();
  const inputId = useId();
  const [title, setTitle] = useState("");
  const submitting = operation === "rename";
  const [error, setError] = useState<string | null>(null);
  const shown = useShownProject(project, (opened) => {
    setTitle(opened.title);
    setError(null);
  });
  const trimmed = title.trim();

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!project || !trimmed || operation || !onStart(project.name)) return;
    setError(null);
    try {
      if (trimmed !== project.title) {
        await API.updateProject(project.name, { title: trimmed });
        await onDone();
      }
      onClose();
    } catch (err) {
      setError(errMsg(err));
    } finally {
      onFinish(project.name);
    }
  };

  return (
    <Dialog
      open={project !== null}
      onOpenChange={(open) => {
        if (!open && !submitting) onClose();
      }}
    >
      <DialogContent size="sm">
        <DialogHeader>
          <DialogTitle>{t("dashboard:lobby_rename_title")}</DialogTitle>
          <DialogDescription>{t("dashboard:lobby_rename_desc", { name: shown?.name ?? "" })}</DialogDescription>
        </DialogHeader>
        <DialogBody>
          <form id={formId} className="flex flex-col gap-2" onSubmit={(event) => void submit(event)}>
            <Label htmlFor={inputId}>{t("dashboard:lobby_rename_label")}</Label>
            <Input id={inputId} disabled={submitting} value={title} onChange={(event) => setTitle(event.target.value)} />
            {error && (
              <p role="alert" className="text-sm text-destructive">
                {error}
              </p>
            )}
          </form>
        </DialogBody>
        <DialogFooter>
          <Button variant="outline" disabled={submitting} onClick={onClose}>
            {t("common:cancel")}
          </Button>
          <Button type="submit" form={formId} disabled={!trimmed || !!operation}>
            {submitting && <Loader2 data-icon="inline-start" className="animate-spin" aria-hidden />}
            {t("common:save")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function DeleteProjectDialog({ project, operation, onStart, onFinish, onClose, onDone }: ProjectDialogProps) {
  const { t } = useTranslation("dashboard");
  const submitting = operation === "delete";
  const shown = useRetainedValue(project);
  const title = shown ? getProjectDisplayName(shown.title, t("untitled_project")) : "";

  const handleDelete = async () => {
    if (!project || operation || !onStart(project.name)) return;
    try {
      await API.deleteProject(project.name);
      await onDone();
      onClose();
    } finally {
      onFinish(project.name);
    }
  };

  return (
    <ConfirmDeleteDialog
      open={project !== null}
      title={t("lobby_delete_title", { title })}
      description={t("lobby_delete_desc")}
      confirmLabel={t("delete_project")}
      pending={submitting}
      confirmDisabled={!!operation}
      onClose={onClose}
      onConfirm={handleDelete}
    >
      <p className="font-mono text-xs break-all text-muted-foreground">{shown?.name}</p>
    </ConfirmDeleteDialog>
  );
}
