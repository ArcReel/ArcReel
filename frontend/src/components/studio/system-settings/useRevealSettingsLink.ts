import { useIsMobile } from "@/hooks/useIsMobile";

function reveal(link: HTMLAnchorElement | null) {
  link?.scrollIntoView({
    block: "nearest",
    inline: "nearest",
    behavior: document.documentElement.dataset.sgMotion === "reduce" ? "instant" : "smooth",
  });
}

export function useRevealSettingsLink() {
  return useIsMobile() ? reveal : undefined;
}
