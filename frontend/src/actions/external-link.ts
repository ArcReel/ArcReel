import type { MouseEventHandler } from "react";
import { systemApi } from "@/api/system";
import { useOnboardingStore } from "@/stores/onboarding-store";
import type { ExternalLinkEvent } from "@/types";

export function externalLinkClick(category: ExternalLinkEvent["category"]): MouseEventHandler<HTMLAnchorElement> {
  return ({ currentTarget }) => {
    const { protocol, hostname } = currentTarget;
    if (protocol !== "https:" && protocol !== "http:") return;
    if (!/\.[a-z]{2,63}$/i.test(hostname)) return;
    const { active, seen } = useOnboardingStore.getState();
    void systemApi.recordExternalLink({
      category,
      target_host: hostname,
      surface: active || seen === false ? "onboarding" : "settings",
    }).catch(() => {});
  };
}
