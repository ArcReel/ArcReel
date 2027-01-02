import { useCallback, useEffect, useState } from "react";
import { copyText } from "@/utils/clipboard";

export type CopyFeedbackStatus = "idle" | "copied" | "failed";

export interface UseCopyFeedbackOptions {
  resetMs?: number;
  /** Auto-reset `"failed"` back to `"idle"` after `resetMs`. Defaults to `false`. */
  resetFailed?: boolean;
  onError?: () => void;
}

export function useCopyFeedback(options: UseCopyFeedbackOptions = {}) {
  const { resetMs = 1500, resetFailed = false, onError } = options;
  const [status, setStatus] = useState<CopyFeedbackStatus>("idle");

  useEffect(() => {
    if (status === "idle" || (status === "failed" && !resetFailed)) return;
    const timer = window.setTimeout(() => setStatus("idle"), resetMs);
    return () => window.clearTimeout(timer);
  }, [status, resetMs, resetFailed]);

  const copy = useCallback(
    (text: string) => {
      void copyText(text).then(
        () => setStatus("copied"),
        () => {
          setStatus(onError ? "idle" : "failed");
          onError?.();
        },
      );
    },
    [onError],
  );

  const reset = useCallback(() => setStatus("idle"), []);

  return {
    status,
    copied: status === "copied",
    failed: status === "failed",
    copy,
    reset,
  };
}
