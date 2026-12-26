import { useCallback, useRef } from "react";
import { useIsMobile } from "@/hooks/useIsMobile";

export function useRevealSettingsLink() {
  const mobile = useIsMobile();
  const previous = useRef<HTMLAnchorElement | null>(null);
  const reveal = useCallback((link: HTMLAnchorElement | null) => {
    if (!link) return;
    const instant = !previous.current || previous.current === link ||
      document.documentElement.dataset.sgMotion === "reduce" ||
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    link.scrollIntoView({ block: "nearest", inline: "center", behavior: instant ? "instant" : "smooth" });
    previous.current = link;
  }, []);
  return mobile ? reveal : undefined;
}
