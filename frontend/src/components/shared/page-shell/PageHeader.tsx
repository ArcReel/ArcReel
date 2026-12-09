import type { ReactNode } from "react";
import { cn } from "cn";
import { ChevronLeft } from "lucide-react";

import { TruncatedText } from "@/components/shared/TruncatedText";
import { Button } from "@/components/ui/button";

interface PageHeaderProps {
  back?: { label: string; onClick: () => void };
  title?: string;
  subtitle?: string;
  children?: ReactNode;
  actions?: ReactNode;
  wrapOnNarrow?: boolean;
}

export function PageHeader({ back, title, subtitle, children, actions, wrapOnNarrow = false }: PageHeaderProps) {
  return (
    <header
      className={cn(
        "flex h-14 shrink-0 items-center gap-3 border-b border-border pr-6 pl-3 xl:pr-8",
        wrapOnNarrow && "max-lg:h-auto max-lg:flex-wrap max-lg:gap-2 max-lg:py-2",
      )}
    >
      <div className={cn("flex min-w-0 flex-1 items-center gap-3", wrapOnNarrow && "max-lg:basis-full")}>
        {back && (
          <>
            <Button variant="ghost" onClick={back.onClick}>
              <ChevronLeft aria-hidden data-icon="inline-start" />
              {back.label}
            </Button>
            <span aria-hidden className="h-4 w-px shrink-0 bg-border" />
          </>
        )}
        {title && (
          <h1 className="min-w-0 text-base font-medium">
            <TruncatedText text={title} />
          </h1>
        )}
        {subtitle && <TruncatedText text={subtitle} className="text-sm text-muted-foreground" />}
        {children}
      </div>
      {actions && (
        <div
          className={cn(
            "flex shrink-0 items-center gap-2",
            wrapOnNarrow && "max-lg:min-w-0 max-lg:basis-full max-lg:flex-wrap",
          )}
        >
          {actions}
        </div>
      )}
    </header>
  );
}
