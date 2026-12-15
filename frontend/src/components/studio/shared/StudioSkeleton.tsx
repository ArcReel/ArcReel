import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

function Skeleton({ className, children }: { className: string; children: ReactNode }) {
  const { t, ready } = useTranslation("common");
  return <div className={className} role="status" aria-busy aria-label={ready ? t("loading") : undefined}>
    {children}
  </div>;
}

function Bar({ className = "h-3 w-full" }: { className?: string }) {
  return <div aria-hidden className={`rounded-lg bg-foreground/10 motion-safe:in-data-[sg-motion=full]:animate-pulse ${className}`} />;
}

function Toolbar({ height }: { height: string }) {
  return <div className={`flex shrink-0 items-center justify-between gap-4 border-b px-4 ${height}`}>
    <Bar className="h-4 w-32" /><Bar className="h-8 w-24" />
  </div>;
}

function Paragraphs() {
  return <div aria-hidden className="mx-auto max-w-[44rem] space-y-7">
    {["w-3/4", "w-1/3", "w-4/5", "w-1/2", "w-2/3", "w-1/4"].map((width, i) =>
      <div className="flex items-start gap-5" key={width}>
        <span className="font-mono text-xs text-muted-foreground">0{i + 1}</span>
        <div className="flex-1 space-y-4 pt-1">
          <Bar /><Bar className={`h-3 ${width}`} />
        </div>
      </div>)}
  </div>;
}

export function EpisodeSourceSkeleton() {
  return <Skeleton className="space-y-5 p-4">
    <Bar className="h-10 w-full" />
    <Paragraphs />
  </Skeleton>;
}

function Desk() {
  return <>
    <Toolbar height="h-[48px]" />
    <div className="min-h-0 flex-1 overflow-hidden px-8 py-7"><Paragraphs /></div>
    <div className="flex shrink-0 items-center gap-3 border-t px-4 py-3">
      <Bar className="mr-auto h-3 w-1/3" /><Bar className="h-8 w-24" /><Bar className="h-8 w-32" />
    </div>
  </>;
}

export function SourceDeskSkeleton() {
  return <Skeleton className="flex min-h-0 flex-1 flex-col"><Desk /></Skeleton>;
}

export function InspectorSkeleton() {
  return <div aria-hidden className="space-y-4">
    <Bar className="h-4 w-24" /><Bar /><Bar /><Bar className="h-3 w-2/3" />
    <div className="space-y-5 border-t pt-4">
      <Bar className="h-4 w-1/3" />
      {[1, 2, 3].map(row => <div key={row} className="space-y-3 px-2 py-2">
        <Bar className="h-3 w-1/2" /><Bar className="h-1 w-full" />
      </div>)}
    </div>
  </div>;
}

function TopBar() {
  return <div className="glass-surface sg-topbar flex h-[52px] shrink-0 items-center justify-between gap-4 rounded-[1.125rem] px-4">
    <Bar className="h-4 w-28" /><Bar className="h-9 w-1/3 rounded-full" /><Bar className="h-7 w-24" />
  </div>;
}

export function StudioWorkbenchSkeleton() {
  return <Skeleton className="surface-canvas flex h-dvh gap-[8px] overflow-hidden p-[8px]">
    <div className="surface-island w-[220px] shrink-0 space-y-6 overflow-hidden p-3 max-md:w-14">
      <Bar className="h-10 w-full" />
      {["w-3/4", "w-1/2", "w-2/3", "w-4/5", "w-1/3"].map(width =>
        <div key={width} className="flex items-center gap-3">
          <Bar className="size-5 shrink-0" /><Bar className={`h-3 max-md:hidden ${width}`} />
        </div>)}
    </div>
    <div className="flex min-w-0 flex-1 flex-col gap-[8px]">
      <TopBar />
      <div className="flex min-h-0 flex-1 gap-[8px]">
        <div className="surface-island flex min-w-0 flex-1 flex-col overflow-hidden"><Desk /></div>
        <div className="surface-island w-[300px] shrink-0 overflow-hidden max-[1180px]:hidden">
          <div className="flex h-10 items-center border-b px-3"><Bar className="h-4 w-20" /></div>
          <div className="p-3"><InspectorSkeleton /></div>
        </div>
      </div>
    </div>
  </Skeleton>;
}

export function LobbyCardsSkeleton() {
  return <div aria-busy className="grid grid-cols-[repeat(auto-fill,minmax(16rem,1fr))] gap-4">
    {[1, 2, 3, 4].map(card => <div key={card} className="space-y-3">
      <Bar className="aspect-video w-full rounded-xl" /><Bar className="h-4 w-2/3" /><Bar className="h-3 w-1/3" />
    </div>)}
  </div>;
}

export function StudioLobbySkeleton() {
  return <Skeleton className="surface-canvas flex h-dvh flex-col gap-2 overflow-hidden p-2">
    <TopBar />
    <div className="surface-island min-h-0 flex-1 overflow-hidden">
      <div className="mx-auto max-w-7xl space-y-5 p-6"><Bar className="h-8 w-32" /><LobbyCardsSkeleton /></div>
    </div>
  </Skeleton>;
}

export function ScriptCardsSkeleton({ diff = false }: { diff?: boolean }) {
  return <Skeleton className="space-y-3">
    {[1, 2, 3].map(row => <div key={row} className="space-y-4 rounded-xl bg-muted/35 p-4 ring-1 ring-border/50">
      <Bar className="h-4 w-24" />
      <div className={diff ? "grid grid-cols-2 gap-2" : ""}>
        <div className="space-y-3 p-2"><Bar /><Bar className="h-3 w-2/3" /></div>
        {diff && <div className="space-y-3 rounded-lg bg-primary/5 p-2"><Bar /><Bar className="h-3 w-3/4" /></div>}
      </div>
    </div>)}
  </Skeleton>;
}

export function HistorySkeleton() {
  return <div className="flex min-h-0 flex-1 gap-3 px-4 pb-4 max-md:flex-col">
    <div className="w-[17rem] shrink-0 space-y-1.5 overflow-hidden p-1 max-md:max-h-1/4 max-md:w-full">
      {[1, 2, 3, 4, 5].map(row => <div key={row} className="space-y-2 rounded-xl px-3 py-3 first:bg-card">
        <Bar className="h-4 w-4/5" /><Bar className="h-3 w-1/2" />
      </div>)}
    </div>
    <div className="surface-island min-h-0 min-w-0 flex-1 overflow-hidden">
      <Toolbar height="h-14" />
      <div className="p-4"><ScriptCardsSkeleton diff /></div>
    </div>
  </div>;
}
