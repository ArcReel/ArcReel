import type { ReactNode } from "react";

interface DetailPaneProps {
  header?: ReactNode;
  footer?: ReactNode;
  children: ReactNode;
}

export function DetailPane({ header, footer, children }: DetailPaneProps) {
  return (
    <div className="relative flex min-h-0 min-w-0 flex-1 flex-col">
      {header && <div className="shrink-0 border-b border-border px-4 py-4 sm:px-6">{header}</div>}
      <div className="relative min-h-0 flex-1 overflow-y-auto [scrollbar-gutter:stable]">{children}</div>
      {footer && (
        <div className="glass-surface m-2 shrink-0 rounded-2xl px-4 py-3 sm:px-5 empty:hidden">
          <div className="mx-auto w-full max-w-4xl">{footer}</div>
        </div>
      )}
    </div>
  );
}
