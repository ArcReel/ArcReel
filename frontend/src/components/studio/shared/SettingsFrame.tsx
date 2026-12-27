import type { ReactNode } from "react";

/** 导航岛与内容岛。窄于约 760px 时导航收为内容上方的一行，同一组按钮只渲染一次。 */
export function SettingsFrame({ nav, children }: { nav: ReactNode; children: ReactNode }) {
  return (
    <div className="@container/settings flex min-h-0 min-w-0 flex-1 flex-col">
      <div className="grid min-h-0 flex-1 grid-cols-1 grid-rows-[auto_minmax(0,1fr)] gap-(--studio-gap) md:@3xl/settings:grid-cols-[13rem_minmax(0,1fr)] md:@3xl/settings:grid-rows-1">
        <aside className="surface-island relative flex min-w-0 flex-col gap-2 p-2 md:@3xl/settings:min-h-0 md:@3xl/settings:overflow-y-auto">
          {nav}
        </aside>
        <main data-testid="studio-stage" className="flex min-h-0 min-w-0 flex-col gap-2 overflow-hidden">
          {children}
        </main>
      </div>
    </div>
  );
}
