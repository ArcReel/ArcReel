import { useEffect, useId, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { AlertCircle, Bot, Loader2 } from "lucide-react";

import { API, type AgentProfileStatus } from "@/api";
import { Alert, AlertDescription } from "@/components/ui/alert";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogBody,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { useAppStore } from "@/stores/app-store";
import { errMsg, voidCall } from "@/utils/async";

function sameFiles(left: string[], right: string[]) {
  return left.length === right.length && left.every((file, index) => file === right[index]);
}

function FileList({ files, label }: { files: string[]; label?: string }) {
  return (
    <ul aria-label={label} className="flex flex-col gap-1">
      {files.map((file) => (
        <li key={file} className="font-mono text-xs break-all text-muted-foreground">
          {file}
        </li>
      ))}
    </ul>
  );
}

export function AgentProfileStatusRow({ projectName }: { projectName: string }) {
  const { t } = useTranslation("dashboard");
  const titleId = useId();
  const [status, setStatus] = useState<AgentProfileStatus | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadCount, setLoadCount] = useState(0);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [filesChanged, setFilesChanged] = useState(false);
  const [resetting, setResetting] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    API.getAgentProfileStatus(projectName, { signal: controller.signal }).then(
      (next) => {
        if (controller.signal.aborted) return;
        setStatus(next);
        setLoadError(null);
      },
      (error: unknown) => {
        if (!controller.signal.aborted) setLoadError(errMsg(error));
      },
    );
    return () => controller.abort();
  }, [projectName, loadCount]);

  const openReset = async () => {
    try {
      const latest = await API.getAgentProfileStatus(projectName);
      setStatus(latest);
      setFilesChanged(false);
      setConfirmOpen(latest.customized);
    } catch (error) {
      useAppStore.getState().pushToast(t("agent_profile_reset_failed", { message: errMsg(error) }), "error");
    }
  };

  const reset = async () => {
    setResetting(true);
    try {
      const latest = await API.getAgentProfileStatus(projectName);
      if (!status || !sameFiles(status.customized_files, latest.customized_files)) {
        setStatus(latest);
        setFilesChanged(latest.customized);
        if (!latest.customized) setConfirmOpen(false);
        return;
      }
      setStatus(await API.resetAgentProfile(projectName));
      setConfirmOpen(false);
    } catch (error) {
      useAppStore.getState().pushToast(t("agent_profile_reset_failed", { message: errMsg(error) }), "error");
    } finally {
      setResetting(false);
    }
  };

  let summary: ReactNode;
  if (loadError) {
    summary = (
      <span className="flex min-w-0 items-center gap-1.5 text-destructive">
        <AlertCircle aria-hidden className="size-4 shrink-0" />
        <span className="min-w-0 wrap-break-word">{t("agent_profile_load_failed", { message: loadError })}</span>
      </span>
    );
  } else if (!status) {
    summary = (
      <span className="flex items-center gap-1.5 text-muted-foreground">
        <Loader2 aria-hidden className="size-4 animate-spin" />
        {t("common:loading")}
      </span>
    );
  } else {
    summary = (
      <span className="text-muted-foreground">
        {status.customized
          ? t("agent_profile_customized", { count: status.customized_files.length })
          : t("agent_profile_builtin")}
      </span>
    );
  }

  return (
    <section aria-labelledby={titleId} className="flex flex-col gap-3 rounded-lg border border-border px-4 py-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-sm">
        <Bot aria-hidden className="size-4 shrink-0 text-muted-foreground" />
        <h3 id={titleId} className="font-medium text-foreground">
          {t("agent_profile_title")}
        </h3>
        <div role="status" className="min-w-0 flex-1">
          {summary}
        </div>
        {loadError ? (
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              setLoadError(null);
              setLoadCount((count) => count + 1);
            }}
          >
            {t("common:retry")}
          </Button>
        ) : status?.customized ? (
          <Button variant="outline" size="sm" onClick={() => voidCall(openReset())}>
            {t("agent_profile_reset")}
          </Button>
        ) : null}
      </div>
      {!loadError && status?.customized ? (
        <div className="flex flex-col gap-2 border-t border-border pt-3">
          <p className="text-sm text-muted-foreground">{t("agent_profile_description")}</p>
          <FileList files={status.customized_files} label={t("agent_profile_affected_files")} />
        </div>
      ) : null}

      <AlertDialog
        open={confirmOpen}
        onOpenChange={(next) => {
          if (!next && !resetting) setConfirmOpen(false);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("agent_profile_reset_confirm_title")}</AlertDialogTitle>
            <AlertDialogDescription>{t("agent_profile_reset_confirm_description")}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogBody tabIndex={0} role="region" aria-label={t("agent_profile_affected_files")}>
            {filesChanged ? (
              <Alert className="mb-3">
                <AlertCircle aria-hidden />
                <AlertDescription>{t("agent_profile_files_changed")}</AlertDescription>
              </Alert>
            ) : null}
            <FileList files={status?.customized_files ?? []} />
          </AlertDialogBody>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={resetting}>{t("common:cancel")}</AlertDialogCancel>
            <AlertDialogAction variant="destructive" disabled={resetting} onClick={() => voidCall(reset())}>
              {resetting && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
              {resetting ? t("agent_profile_resetting") : t("agent_profile_reset_confirm")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  );
}
