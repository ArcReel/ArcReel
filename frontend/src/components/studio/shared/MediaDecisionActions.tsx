import type { ReactNode } from "react";

interface MediaDecisionActionsProps {
  notice?: ReactNode;
  freeAction?: ReactNode;
  children: ReactNode;
}

export function MediaDecisionActions({ notice, freeAction, children }: MediaDecisionActionsProps) {
  return (
    <div className="@container w-full space-y-1.5">
      {notice && <div className="rounded-xl bg-warn/10 px-2.5 py-1.5 text-xs">{notice}</div>}
      <div className="flex flex-col gap-1.5 @[300px]:flex-row @[300px]:flex-wrap @[300px]:items-center">
        {freeAction && <div className="min-w-0 max-w-full @[300px]:flex-auto">{freeAction}</div>}
        <div className="min-w-0 wrap-anywhere @[300px]:flex-[1_1_12rem]">{children}</div>
      </div>
    </div>
  );
}
