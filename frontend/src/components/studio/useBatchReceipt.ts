import { useLayoutEffect, useRef, useState } from "react";
import { enqueueGeneration } from "@/actions/generation";
import { useAppStore } from "@/stores/app-store";
import type { FocusTarget, GenerationEstimateRequest, GenerationSubmission } from "@/types";
import { errMsg } from "@/utils/async";
import { useStudioStore } from "./studio-store";

interface ReceiptNotice {
  text: string;
  target: FocusTarget;
}

/** 回执在原选区提交到 DOM 后才算送达。在此之前换选区或离开，逐项结果转交铃铛，写请求照常完成。 */
export function useBatchReceipt<T>(project: string, key: string) {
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
    const delivery: { notify?: () => void } = {};
    pending.current = delivery;
    try {
      const value = describe(await enqueueGeneration(project, request));
      const notify = () => {
        const { text, target } = notice(value);
        const app = useAppStore.getState();
        // 工作区通知只属于当前项目。离开项目后也给出结果，不在另一个项目定位同名对象。
        if (useStudioStore.getState().project !== project) app.pushToast(`${project} · ${text}`, "info");
        else app.pushNotification(text, "info", { target, silent: !!document.getElementById("shot-grid-title") });
      };
      if (pending.current === delivery) {
        delivery.notify = notify;
        setReceipt({ key, value });
      } else notify();
    } catch (error) {
      useAppStore.getState().pushToast(errMsg(error), "error");
    } finally {
      setBusy(false);
    }
  };
  return { busy, receipt: receipt?.value, clear: () => setReceipt(undefined), submit };
}
