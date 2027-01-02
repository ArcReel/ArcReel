import { useCallback, useEffect, useRef, useState } from "react";

interface UseInlineConfirmFocusOptions {
  confirming: boolean;
  busy?: boolean;
  onClose: () => void;
}

/** Manages focus transfer into an inline confirm control and optional focus restoration on dismiss. */
export function useInlineConfirmFocus({ confirming, busy = false, onClose }: UseInlineConfirmFocusOptions) {
  const triggerRef = useRef<HTMLButtonElement>(null);
  const confirmRef = useRef<HTMLButtonElement>(null);
  const returnFocusRef = useRef(false);

  useEffect(() => {
    if (confirming) {
      if (!busy) confirmRef.current?.focus();
    } else if (returnFocusRef.current) {
      returnFocusRef.current = false;
      triggerRef.current?.focus();
    }
  }, [confirming, busy]);

  const close = useCallback(
    (returnFocus: boolean) => {
      returnFocusRef.current = returnFocus;
      onClose();
    },
    [onClose],
  );

  const dismiss = useCallback(
    (returnFocus: boolean) => {
      if (busy) return;
      close(returnFocus);
    },
    [busy, close],
  );

  return { triggerRef, confirmRef, dismiss, close };
}

export function useInlineConfirm(busy = false) {
  const [confirming, setConfirming] = useState(false);
  const onClose = useCallback(() => setConfirming(false), []);
  const focus = useInlineConfirmFocus({ confirming, busy, onClose });
  const open = useCallback(() => setConfirming(true), []);
  return { confirming, open, ...focus };
}
