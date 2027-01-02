import { memo, useCallback, useEffect, useLayoutEffect, useRef, useState, type FocusEvent, type SyntheticEvent } from "react";
import { cn } from "cn";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";

interface TruncatedTextProps {
  text: string;
  className?: string;
  focusable?: boolean;
}

function isElementTruncated(el: HTMLElement | null): boolean {
  return Boolean(el && el.scrollWidth - el.clientWidth > 1);
}

export const TruncatedText = memo(function TruncatedText({
  text,
  className,
  focusable = true,
}: TruncatedTextProps) {
  const ref = useRef<HTMLSpanElement>(null);
  const restoreFocusRef = useRef(false);
  const openedByLazyMountRef = useRef(false);
  const prevTextRef = useRef(text);
  const [mounted, setMounted] = useState(false);
  const [open, setOpen] = useState(false);

  // 仅在用户实际悬停或聚焦并确认发生截断后才挂载 Tooltip，避免列表挂载时对每个元素
  // 同步读写 scrollWidth/clientWidth、注册 ResizeObserver 及预建数百个 Tooltip 子树。
  const activateIfTruncated = useCallback((event: SyntheticEvent<HTMLSpanElement>) => {
    const el = event.currentTarget;
    if (!isElementTruncated(el)) return;
    restoreFocusRef.current = document.activeElement === el;
    openedByLazyMountRef.current = true;
    setMounted(true);
    setOpen(true);
  }, []);

  useLayoutEffect(() => {
    if (!mounted || !restoreFocusRef.current) return;
    restoreFocusRef.current = false;
    ref.current?.focus({ preventScroll: true });
  }, [mounted]);

  useEffect(() => {
    if (prevTextRef.current === text) return;
    prevTextRef.current = text;
    if (open && !isElementTruncated(ref.current)) {
      openedByLazyMountRef.current = false;
      setOpen(false);
    }
  }, [open, text]);

  const handleOpenChange = useCallback((nextOpen: boolean) => {
    openedByLazyMountRef.current = false;
    if (!nextOpen) {
      setOpen(false);
      return;
    }
    setOpen(isElementTruncated(ref.current));
  }, []);

  const handleLeave = useCallback((event: SyntheticEvent<HTMLElement>) => {
    if (openedByLazyMountRef.current && document.activeElement !== event.currentTarget) {
      openedByLazyMountRef.current = false;
      setOpen(false);
    }
  }, []);

  const handleBlur = useCallback((_event: FocusEvent<HTMLElement>) => {
    if (openedByLazyMountRef.current) {
      openedByLazyMountRef.current = false;
      setOpen(false);
    }
  }, []);

  const mergedClassName = cn("block min-w-0 truncate", className);
  const tabIndex = focusable ? 0 : undefined;

  if (!mounted) {
    return (
      <span
        ref={ref}
        tabIndex={tabIndex}
        onPointerEnter={activateIfTruncated}
        onFocus={activateIfTruncated}
        className={mergedClassName}
      >
        {text}
      </span>
    );
  }

  return (
    <Tooltip open={open} onOpenChange={handleOpenChange}>
      <TooltipTrigger
        onPointerLeave={handleLeave}
        onMouseLeave={handleLeave}
        onBlur={handleBlur}
        render={
          <span
            ref={ref}
            tabIndex={tabIndex}
            className={mergedClassName}
          />
        }
      >
        {text}
      </TooltipTrigger>
      <TooltipContent>{text}</TooltipContent>
    </Tooltip>
  );
});
