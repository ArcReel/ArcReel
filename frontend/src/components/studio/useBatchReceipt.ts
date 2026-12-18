import { useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "wouter";
import { enqueueGeneration } from "@/actions/generation";
import { useAppStore } from "@/stores/app-store";
import type { FocusTarget, GenerationEstimateRequest, GenerationSubmission } from "@/types";
import { errMsg } from "@/utils/async";
import { buildStudioPath, type StudioLocation } from "./studio-location";
import { useStudioStore } from "./studio-store";

interface ReceiptNotice {
  text: string;
  target?: FocusTarget;
}

/** 返回地址只取提交时的项目与目标。按钮点击经 wouter 进入当前的离开拦截。 */
export function useReceiptAction() {
  const [, navigate] = useLocation();
  const { t } = useTranslation("dashboard");
  return (origin: Pick<StudioLocation, "project" | "view" | "episode" | "stage" | "selection">) => {
    const href = buildStudioPath({ ...origin, session: null, approvalId: null, settingsTab: null });
    return { label: t("view_location"), onClick: () => navigate(href) };
  };
}

/** 回执在原选区提交到 DOM 后才算送达。在此之前换选区或离开，逐项结果转交铃铛，写请求照常完成。 */
export function useBatchReceipt<T>(project: string, key: string, episode?: number) {
  const receiptAction = useReceiptAction();
  const [busy, setBusy] = useState(false);
  const [receipt, setReceipt] = useState<{ key: string; value: T }>();
  if (receipt && receipt.key !== key) setReceipt(undefined);
  const pending = useRef<{ notify?: () => void } | null>(null);
  useLayoutEffect(() => () => {
    pending.current?.notify?.();
    pending.current = null;
  }, [key]);
  useLayoutEffect(() => {
    if (receipt) pending.current = null;
  }, [receipt]);

  const submit = async (
    request: GenerationEstimateRequest,
    describe: (result: GenerationSubmission) => T,
    notice: (value: T) => ReceiptNotice,
  ) => {
    if (busy || receipt || !request.unit_ids?.length) return;
    setBusy(true);
    const origin = {
      project, episode: request.action === "asset" ? null : request.episode_id ?? episode ?? null,
      view: request.action === "asset" ? "assets" : "workbench", stage: "shots",
    } as const;
    const delivery: { notify?: () => void } = {};
    pending.current = delivery;
    try {
      const result = await enqueueGeneration(project, request);
      const value = describe(result);
      const notify = () => {
        const { text, target } = notice(value);
        const app = useAppStore.getState();
        if (useStudioStore.getState().project !== project) {
          const selection = target?.kind === "asset" || target?.kind === "shot" ? target : null;
          app.pushNotification(`${project} · ${text}`, "info", { action: receiptAction({ ...origin, selection }) });
        } else app.pushNotification(text, "info", { target, silent: !!document.getElementById("shot-grid-title") });
      };
      if (pending.current === delivery) {
        delivery.notify = notify;
        setReceipt({ key, value });
      } else notify();
      return pending.current === delivery && result.generation_batch.members.some(m => m.receipt === "submitted" && m.task_id);
    } catch (error) {
      const app = useAppStore.getState();
      if (pending.current === delivery) app.pushToast(errMsg(error), "error");
      else app.pushNotification(`${project} · ${errMsg(error)}`, "error", { action: receiptAction({ ...origin, selection: null }) });
    } finally {
      setBusy(false);
    }
  };
  return { busy, receipt: receipt?.value, clear: () => setReceipt(undefined), submit };
}
