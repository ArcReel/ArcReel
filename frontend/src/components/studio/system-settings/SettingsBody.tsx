import { createContext, useContext, useMemo, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { cn } from "cn";

export type ContainerTier = "constrained" | "full" | "bleed";

interface FooterSlot {
  tier: Exclude<ContainerTier, "bleed">;
  element: HTMLElement | null;
}

const FooterSlotContext = createContext<FooterSlot | null>(null);

/** 页面主体：按容器档位排版正文，非全出血档在底部提供 SettingsFooter 的保存栏插槽。 */
export function SettingsBody({ tier, children }: { tier: ContainerTier; children: ReactNode }) {
  const [footerElement, setFooterElement] = useState<HTMLDivElement | null>(null);
  const footerSlot = useMemo<FooterSlot | null>(
    () => (tier === "bleed" ? null : { tier, element: footerElement }),
    [tier, footerElement],
  );

  return (
    <div className="sg-settings-enter flex min-h-0 min-w-0 flex-1 flex-col">
      <FooterSlotContext.Provider value={footerSlot}>
        {tier === "bleed" ? (
          <main className="@container/page relative flex min-h-0 min-w-0 flex-1 flex-col">{children}</main>
        ) : (
          <main className="relative min-h-0 min-w-0 flex-1 overflow-y-auto [scrollbar-gutter:stable]">
            <div className="p-4 sm:p-6 xl:p-8">
              <div className={cn("@container/page mx-auto min-w-0", tier === "constrained" ? "max-w-3xl" : "max-w-[82rem]")}>
                {children}
              </div>
            </div>
          </main>
        )}
      </FooterSlotContext.Provider>
      {tier !== "bleed" && (
        <div
          ref={setFooterElement}
          className="glass-surface m-2 shrink-0 rounded-2xl px-5 py-3 empty:hidden"
        />
      )}
    </div>
  );
}

export function SettingsFooter({ children, constrained = false }: { children: ReactNode; constrained?: boolean }) {
  const slot = useContext(FooterSlotContext);
  if (!slot) return children;
  if (!slot.element) return null;
  return createPortal(
    <div className={cn("mx-auto min-w-0", constrained || slot.tier === "constrained" ? "max-w-3xl" : "max-w-[82rem]")}>{children}</div>,
    slot.element,
  );
}
