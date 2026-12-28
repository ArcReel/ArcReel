import { useProjectsStore } from "@/stores/projects-store";
import { aspectValue, previewAspect } from "@/utils/preview-aspect";
import { useGlobalShellClass, useTopBarChrome, useWindowChrome } from "@/desktop/host";
import type { AssetSheetType } from "@/types";
import { assetAspect, assetGrid } from "../assets/model/asset-type-icons";
import { useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { PreviewCanvas } from "./PreviewCanvas";
import { useStudioLayout } from "../layout/useStudioLayout";
import type { StudioLocation, StudioStage } from "../studio-location";
import { PreviewCanvas as ShotCanvas, PreviewGrid, StageFrame } from "../shots/ShotPreviewLayout";
import { stripStyle, useStripSize } from "../shots/strip-size";
import { useStudio } from "../studio-context";
import { SettingsFrame } from "./SettingsFrame";

function Skeleton({ className, children }: { className: string; children: ReactNode }) {
  const { t, ready } = useTranslation("common");
  return <div className={className} role="status" aria-busy aria-label={ready ? t("loading") : undefined}>
    {children}
  </div>;
}

function Bar({ className = "h-3 w-full" }: { className?: string }) {
  return <div aria-hidden className={`rounded-lg bg-foreground/10 sg-skeleton-delayed sg-skeleton-pulse ${className}`} />;
}

function Toolbar({ height, children }: { height: string; children?: ReactNode }) {
  return <div className={`${children ? "" : "sg-skeleton-delayed"} flex shrink-0 items-center justify-between gap-4 border-b px-4 ${height}`}>
    {children ?? <Bar className="h-4 w-32" />}<Bar className="h-8 w-24" />
  </div>;
}

function Paragraphs() {
  return <div aria-hidden className="mx-auto max-w-[44rem] space-y-7">
    {["w-3/4", "w-1/3", "w-4/5", "w-1/2", "w-2/3", "w-1/4"].map((width, i) =>
      <div className="flex items-start gap-5" key={width}>
        <span className="sg-skeleton-delayed font-mono text-xs text-muted-foreground">0{i + 1}</span>
        <div className="flex-1 space-y-4 pt-1">
          <Bar /><Bar className={`h-3 ${width}`} />
        </div>
      </div>)}
  </div>;
}

export function SkillsSkeleton() {
  return <Skeleton className="space-y-3">
    <Bar className="h-5 w-24" />
    <div className="sg-skeleton-delayed surface-island divide-y">
      {[1, 2, 3, 4, 5, 6].map(row => (
        <div key={row} className="flex h-20 items-center gap-3 px-4">
          <Bar className="size-8" />
          <div className="flex-1 space-y-2"><Bar className="h-4 w-1/3" /><Bar className="h-3 w-4/5" /></div>
          <Bar className="h-5 w-9 rounded-full" />
        </div>
      ))}
    </div>
  </Skeleton>;
}

export function MemorySkeleton() {
  return <Skeleton className="flex h-full flex-col gap-5 overflow-hidden">
    <div className="sg-skeleton-delayed surface-island flex items-center gap-4 p-5">
      <Bar className="size-10 shrink-0 rounded-xl" />
      <div className="flex-1 space-y-3"><Bar className="h-4 w-24" /><Bar className="h-3 w-3/4" /></div>
      <Bar className="h-5 w-9 rounded-full" />
    </div>
    <div className="space-y-3">
      <div className="flex gap-3"><Bar className="h-9 flex-1" /><Bar className="h-9 w-28" /></div>
      <Bar className="h-8 w-2/3" />
      {[1, 2, 3, 4].map(row => (
        <div key={row} className="sg-skeleton-delayed surface-island flex items-center gap-3 p-4">
          <Bar className="h-6 w-12" /><Bar className="h-4 w-1/2" /><Bar className="ml-auto h-7 w-24" />
        </div>
      ))}
    </div>
  </Skeleton>;
}

export function EpisodeSourceSkeleton() {
  return <Skeleton className="space-y-5 p-4">
    <Bar className="h-10 w-full" />
    <Paragraphs />
  </Skeleton>;
}

function Desk({ status }: { status?: ReactNode }) {
  return <>
    <Toolbar height="h-[48px]">{status}</Toolbar>
    <div className="min-h-0 flex-1 overflow-hidden px-8 py-7"><Paragraphs /></div>
    <div className="sg-skeleton-delayed flex shrink-0 items-center gap-3 border-t px-4 py-3">
      <Bar className="mr-auto h-3 w-1/3" /><Bar className="h-8 w-24" /><Bar className="h-8 w-32" />
    </div>
  </>;
}

export function SourceDeskSkeleton({ status }: { status?: ReactNode }) {
  return <Skeleton className="flex min-h-0 flex-1 flex-col"><Desk status={status} /></Skeleton>;
}

export function InspectorSkeleton() {
  return <div aria-hidden className="space-y-4">
    <Bar className="h-4 w-24" /><Bar /><Bar /><Bar className="h-3 w-2/3" />
    <div className="sg-skeleton-delayed space-y-5 border-t pt-4">
      <Bar className="h-4 w-1/3" />
      {[1, 2, 3].map(row => <div key={row} className="space-y-3 px-2 py-2">
        <Bar className="h-3 w-1/2" /><Bar className="h-1 w-full" />
      </div>)}
    </div>
  </div>;
}

function TopBar({ global = false }: { global?: boolean }) {
  const chrome = useTopBarChrome(global ? "global" : "studio");
  return <div {...chrome} className={`sg-topbar flex shrink-0 items-center justify-between gap-4 px-4 ${chrome.className}`}>
    <Bar className="h-4 w-28" /><Bar className="h-9 w-1/3 rounded-full" /><Bar className="h-7 w-24" />
  </div>;
}

export function EditStageSkeleton({ header, portrait = false }: { header?: ReactNode; portrait?: boolean }) {
  return <Skeleton className="flex min-h-0 flex-1 flex-col gap-(--studio-gap)">
    <div className="surface-island flex min-h-40 flex-1 flex-col overflow-hidden">
      {header ?? <Toolbar height="h-10" />}
      <div className="@container-size flex min-h-0 flex-1 items-center justify-center bg-muted/60 dark:bg-black/20">
        <PreviewCanvas portrait={portrait} loading />
      </div>
      <div className="sg-skeleton-delayed flex shrink-0 items-center gap-3 border-t px-2 py-1.5">
        <Bar className="h-7 w-24" /><Bar className="h-3 w-32" />
      </div>
    </div>
    <div className="surface-island min-h-0 overflow-hidden pb-1">
      <div className="sg-skeleton-delayed flex items-center justify-between border-b px-2 py-1.5">
        <Bar className="h-7 w-36" /><Bar className="h-3 w-24" />
      </div>
      <div className="sg-skeleton-delayed edit-ruler h-7 border-b max-md:h-10" />
      {["h-[76px] max-md:h-[104px]", "h-10", "h-9", "h-11"].map(height =>
        <div key={height} className={`sg-skeleton-delayed flex items-center gap-4 border-b px-2 py-1 ${height}`}>
          <Bar className="h-3 w-20 shrink-0" /><Bar className="h-full w-2/5" /><Bar className="h-full w-1/3" />
        </div>)}
    </div>
  </Skeleton>;
}

function ShotsPlaceholder({ stagePx, projectName, status }: {
  stagePx: number; projectName: string; status?: ReactNode;
}) {
  const project = useProjectsStore((s) =>
    (s.currentProjectName === projectName ? s.currentProjectData : null) ?? s.projects.find((p) => p.name === projectName),
  );
  const aspect = previewAspect(project);
  const reference = project?.generation_mode === "reference_video";
  const { size } = useStripSize();
  return <>
    <ShotCanvas loading>
      <PreviewGrid portrait={aspectValue(aspect) < 1}><StageFrame aspect={aspect} loading /></PreviewGrid>
    </ShotCanvas>
    <div className="flex shrink-0 flex-wrap items-center gap-1 px-3 py-2">
      <div className="mr-auto min-w-0 flex-1">{status ?? <Bar className="h-4 w-1/3" />}</div>
      <Bar className={reference ? "h-7 w-24" : "h-[calc(1.75rem+6px)] w-32 rounded-full"} />
    </div>
    <div className="sg-skeleton-delayed glass-surface mx-2.5 mb-2.5 flex shrink-0 items-center gap-1 rounded-2xl px-2">
      <Bar className="h-7 w-16" />
      <div style={stripStyle(size, stagePx, aspectValue(aspect))} className="flex min-w-0 flex-1 gap-2 overflow-hidden p-2">
        {[1, 2, 3, 4, 5, 6, 7, 8].map(id =>
          <Bar key={id} className="h-(--strip-h) w-(--strip-w) shrink-0" />)}
      </div>
      <Bar className="h-7 w-24" />
    </div>
  </>;
}

export function ShotsStageSkeleton({ status }: { status?: ReactNode }) {
  const { layout, location } = useStudio();
  return <Skeleton className="relative flex min-h-0 flex-1 flex-col overflow-hidden">
    <ShotsPlaceholder stagePx={layout.stagePx} projectName={location.project} status={status} />
  </Skeleton>;
}

function StageSkeleton({ stage, stagePx, projectName }: { projectName: string; stagePx: number; stage: StudioStage | "source" | "assets" }) {
  if (stage === "assets") return <AssetCatalogSkeleton />;
  if (stage === "edit") return <EditStageSkeleton />;
  if (stage === "shots") return <Skeleton className="flex min-h-0 flex-1 flex-col overflow-hidden"><ShotsPlaceholder stagePx={stagePx} projectName={projectName} /></Skeleton>;
  return <SourceDeskSkeleton />;
}

export function StudioWorkbenchSkeleton({ location }: { location: StudioLocation }) {
  const layout = useStudioLayout(location);
  const chrome = useWindowChrome();
  const fallback = layout.mode === "mobile" ? "script" : "shots";
  const stage = location.view === "workbench" ? location.episode === null ? fallback : location.stage : location.view;
  if (layout.mode === "mobile") {
    return <div className="surface-canvas flex h-dvh flex-col overflow-hidden pt-safe"
      style={{ "--studio-gap": `${layout.gap}px` } as CSSProperties}>
      <div className="sg-topbar flex h-12 shrink-0 items-center gap-2 px-2">
        <Bar className="size-8" /><Bar className="mr-auto h-4 w-1/3" /><Bar className="size-8" />
      </div>
      <div className="flex min-h-0 flex-1 flex-col overflow-hidden bg-card">
        {stage === "materials" ? <MaterialLibrarySkeleton /> : stage === "settings" ? <ProjectSettingsSkeleton /> :
          <StageSkeleton stage={stage} stagePx={layout.stagePx} projectName={location.project} />}
      </div>
      <div className="shrink-0 pb-safe">
        <div className="glass-surface mx-2 my-1.5 flex items-center gap-1 rounded-2xl p-1">
          <Bar className="h-11 flex-1 rounded-full" /><Bar className="size-11" /><Bar className="size-11" />
        </div>
      </div>
    </div>;
  }
  const body = <>
    {layout.sidebar !== "sheet" && <div style={{ width: layout.sidebarPx }}
      className="surface-island shrink-0 space-y-6 overflow-hidden p-3">
      <Bar className="h-10 w-full" />
      {["w-3/4", "w-1/2", "w-2/3", "w-4/5", "w-1/3"].map(width =>
        <div key={width} className="flex items-center gap-3">
          <Bar className="size-5 shrink-0" />{layout.sidebar === "full" && <Bar className={`h-3 ${width}`} />}
        </div>)}
    </div>}
    {layout.agentPx > 0 && <div className="surface-island shrink-0 p-3" style={{ width: layout.agentPx }}><Bar /></div>}
    <div className={`flex min-w-0 flex-1 flex-col ${chrome ? "gap-0" : "gap-(--studio-gap)"}`}>
      {chrome === null && <TopBar />}
      {stage === "materials" ? <MaterialLibrarySkeleton /> : stage === "settings" ? <ProjectSettingsSkeleton /> : (
        <div className="flex min-h-0 flex-1 gap-(--studio-gap)">
          {layout.binPx > 0 && <div className="surface-island shrink-0 space-y-2 overflow-hidden p-2" style={{ width: layout.binPx }}>
            {[1, 2, 3, 4].map(i => <Bar key={i} className="h-14 w-full" />)}
          </div>}
          <div className={stage === "edit" ? "flex min-w-0 flex-1 flex-col" : "surface-island flex min-w-0 flex-1 flex-col overflow-hidden"}>
            <StageSkeleton stage={stage} stagePx={layout.stagePx} projectName={location.project} />
          </div>
          {layout.inspectorPx > 0 && <div className="surface-island shrink-0 overflow-hidden" style={{ width: layout.inspectorPx }}>
            <div className="flex h-10 items-center border-b px-3"><Bar className="h-4 w-20" /></div>
            <div className="p-3">{stage === "assets" ? <AssetInspectorSkeleton /> : <InspectorSkeleton />}</div>
          </div>}
        </div>
      )}
    </div>
  </>;
  if (chrome) {
    return <div className="surface-canvas flex h-dvh flex-col gap-0 overflow-hidden px-(--studio-gap) pb-(--studio-gap) pt-0"
      style={{ "--studio-gap": `${layout.gap}px` } as CSSProperties}>
      <TopBar />
      <div className="flex min-h-0 flex-1 gap-(--studio-gap)">{body}</div>
    </div>;
  }
  return <div className="surface-canvas flex h-dvh gap-(--studio-gap) overflow-hidden p-(--studio-gap)"
    style={{ "--studio-gap": `${layout.gap}px` } as CSSProperties}>
    {body}
  </div>;
}

function SettingsPlaceholder() {
  const nav = <div className="flex gap-0.5 overflow-hidden @3xl/settings:flex-col">
    {[1, 2, 3, 4, 5, 6].map(id => <div key={id} className="sg-skeleton-delayed flex h-9 shrink-0 items-center gap-2 rounded-lg px-2.5 first:bg-muted">
      <Bar className="size-4" /><Bar className="h-3 w-16" />
    </div>)}
  </div>;
  return <SettingsFrame nav={nav}>
    <div className="min-h-0 flex-1 overflow-hidden [scrollbar-gutter:stable]">
      <div className="mx-auto flex max-w-3xl flex-col gap-3">
        <div className="flex h-9 items-center px-2 pt-2"><Bar className="h-5 w-16" /></div>
        <div className="sg-skeleton-delayed surface-island space-y-4 p-5">
          <Bar className="h-5 w-20" />
          <div className="grid grid-cols-1 gap-6 sm:grid-cols-2">
            <div className="space-y-2"><Bar className="h-4 w-16" /><div className="flex gap-2"><Bar className="h-10 w-24" /><Bar className="h-10 w-24" /></div></div>
            <div className="space-y-2"><Bar className="h-4 w-16" /><Bar className="h-4 w-32" /><Bar className="h-4 w-2/3" /></div>
          </div>
        </div>
        <div className="sg-skeleton-delayed surface-island space-y-4 p-5">
          <div className="space-y-1"><Bar className="h-5 w-20" /><Bar className="h-5 w-2/3" /></div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            {[1, 2].map(id => <div key={id} className="space-y-1.5"><Bar className="h-4 w-12" /><Bar className="h-8" /></div>)}
            {[3, 4].map(id => <div key={id} className="space-y-1.5 sm:col-span-2"><Bar className="h-4 w-12" /><Bar className="h-14" /></div>)}
          </div>
        </div>
        <div className="sg-skeleton-delayed surface-island space-y-4 p-5">
          <Bar className="h-5 w-24" />
          <div className="grid grid-cols-1 gap-5 sm:grid-cols-2">
            {[1, 2].map(id => <div key={id} className="space-y-1.5"><Bar className="h-4 w-28" /><Bar className="h-8 w-28" /><Bar className="h-4" /></div>)}
          </div>
        </div>
      </div>
    </div>
  </SettingsFrame>;
}

export function ProjectSettingsSkeleton() {
  return <Skeleton className="flex min-h-0 flex-1 flex-col"><SettingsPlaceholder /></Skeleton>;
}

export function FileRowsSkeleton() {
  return <Skeleton className="space-y-3 p-3">
    <Bar className="h-4 w-2/3" /><Bar className="h-4 w-1/2" /><Bar className="h-4 w-3/4" />
  </Skeleton>;
}

function LobbyCardPlaceholder({ resume = false }: { resume?: boolean }) {
  return <div className={resume
    ? "sg-skeleton-delayed surface-island grid grid-cols-1 overflow-hidden md:grid-cols-[minmax(0,1.05fr)_minmax(0,1fr)]"
    : "sg-skeleton-delayed surface-island overflow-hidden"}>
    <Bar className="aspect-video w-full rounded-none" />
    <div className={resume ? "flex min-w-0 flex-col justify-evenly gap-4 p-4 sm:px-8 sm:py-6" : "flex min-w-0 flex-1 flex-col gap-3 p-4"}>
      <div className="space-y-1">
        <Bar className={resume ? "h-9 w-3/4" : "h-6 w-2/3"} />
        <div className="space-y-1.5">
          {!resume && <Bar className="h-5 w-1/3" />}
          <Bar className="h-4 w-1/2" />
        </div>
      </div>
      <div className="grid grid-cols-4 gap-2">
        {[1, 2, 3, 4].map(id => <div key={id} className="space-y-1.5">
          <Bar className="h-1" /><Bar className="h-4 w-2/3" /><Bar className="h-4 w-1/2" />
        </div>)}
      </div>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="w-1/2 space-y-1"><Bar className="h-5" /><Bar className="h-4 w-2/3" /></div>
        {resume && <Bar className="h-9 w-28" />}
      </div>
    </div>
  </div>;
}

function LobbyCardsSkeleton() {
  const { t, ready } = useTranslation("dashboard");
  return <div className="mx-auto flex max-w-7xl flex-col gap-5 px-3 py-6 sm:px-6">
    <div className="flex flex-wrap items-center gap-3">
      {ready ? <h1 className="mr-auto text-2xl font-semibold tracking-tight">{t("studio_lobby_title")}</h1>
        : <Bar className="mr-auto h-8 w-28" />}
      <Bar className="h-8 w-72 max-w-full" /><Bar className="h-8 w-24" />
    </div>
    <div className="flex flex-wrap items-center justify-between gap-3">
      <Bar className="h-[calc(2rem+6px)] w-72 max-w-full rounded-full" /><Bar className="h-9 w-28" />
    </div>
    <LobbyCardPlaceholder resume />
    <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,17rem),1fr))] gap-4">
      {[1, 2, 3, 4].map(card => <LobbyCardPlaceholder key={card} />)}
    </div>
  </div>;
}

export function AssetInspectorSkeleton() {
  return <div className="space-y-4">
    <Bar className="h-6 w-1/2" />
    <Bar className="mx-auto aspect-[3/4] max-h-[300px] rounded-xl" />
    <InspectorSkeleton />
  </div>;
}

export function AssetCatalogSkeleton() {
  return <Skeleton className="space-y-5 overflow-hidden p-5">
    <div className="sg-skeleton-delayed flex h-[76px] items-center gap-4 rounded-2xl border bg-card/60 px-4">
      <Bar className="size-14 shrink-0 rounded-full" />
      <div className="mr-auto w-32 space-y-2"><Bar className="h-8" /><Bar /></div>
      <Bar className="h-9 w-40" />
    </div>
    <div className="flex flex-wrap justify-between gap-3">
      <Bar className="h-[calc(2rem+6px)] w-64 rounded-full" />
      <Bar className="h-8 w-72" />
    </div>
    <div className="space-y-2"><Bar className="h-7 w-24" /><AssetGridSkeleton /></div>
  </Skeleton>;
}

export function LibraryGridSkeleton({ type }: { type: AssetSheetType | "all" }) {
  return <div className="space-y-2">
    {type === "all" && <Bar className="h-6 w-24" />}
    <AssetGridSkeleton type={type === "all" ? "character" : type} />
  </div>;
}

const MATERIAL_SKELETON_RATIOS = [16 / 9, 3 / 4, 1, 4 / 3, 9 / 16, 4 / 3, 16 / 9, 1, 3 / 4, 16 / 9, 1, 4 / 3];

function MaterialMasonrySkeleton() {
  const grid = useRef<HTMLDivElement>(null);
  const [count, setCount] = useState(5);
  useLayoutEffect(() => {
    const node = grid.current;
    if (!node) return;
    const width = node.clientWidth;
    if (width > 0) setCount(width >= 1280 ? 5 : width >= 980 ? 4 : width >= 680 ? 3 : width >= 420 ? 2 : 1);
  }, []);
  const columns = Array.from({ length: count }, (_, i) => ({ index: i + 1, height: 0, relative: 0, fixed: 0 }));
  return (
    <div
      ref={grid}
      aria-hidden
      className="grid items-start gap-x-3.5"
      style={{ gridTemplateColumns: `repeat(${count}, minmax(0, 1fr))` }}
    >
      {MATERIAL_SKELETON_RATIOS.map((ratio, index) => {
        const column = columns.reduce((a, b) => (a.height <= b.height ? a : b));
        const style: CSSProperties = {
          gridColumn: column.index,
          gridRow: 1,
          marginTop: `calc(${column.relative * 100}% + ${column.fixed}rem)`,
          aspectRatio: ratio,
        };
        column.height += 1 / ratio;
        column.relative += 1 / ratio;
        column.fixed += 0.875;
        return (
          <div
            key={index}
            style={style}
            className="w-full rounded-2xl bg-foreground/[0.06] sg-skeleton-delayed sg-skeleton-pulse dark:bg-white/[0.05]"
          />
        );
      })}
    </div>
  );
}

function LibraryHeaderSkeleton() {
  return (
    <header className="shrink-0 space-y-4 px-5 pt-4 pb-2 md:px-7">
      <div className="flex flex-wrap items-center justify-end gap-2">
        <Bar className="mr-auto h-9 w-36 rounded-full" />
        <Bar className="h-9 w-56 rounded-full sm:w-64" />
        <Bar className="h-9 w-24 rounded-full" />
        <Bar className="h-9 w-20 rounded-full" />
        <Bar className="h-9 w-20 rounded-full" />
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Bar className="h-9 w-72 max-w-full rounded-full" />
      </div>
    </header>
  );
}

function MaterialLibrarySkeleton() {
  return (
    <Skeleton className="surface-island flex min-h-0 flex-1 flex-col overflow-hidden">
      <LibraryHeaderSkeleton />
      <div className="min-h-0 flex-1 overflow-hidden px-5 pt-2 md:px-7">
        <MaterialMasonrySkeleton />
      </div>
    </Skeleton>
  );
}

function isAssetLibrarySearch(): boolean {
  if (typeof window === "undefined") return false;
  const query = new URLSearchParams(window.location.search);
  return query.get("library") === "assets" || query.has("tab") || query.has("q");
}

export function GlobalBodySkeleton({ assets, settings }: { assets?: boolean; settings?: boolean }) {
  if (settings) return (
    <Skeleton className="flex min-h-0 flex-1 gap-2 max-md:flex-col">
      <div className="surface-island flex shrink-0 items-center gap-2 overflow-hidden p-1.5 md:hidden">
        <Bar className="size-[44px] shrink-0" />
        {[1, 2, 3, 4].map(id => <Bar key={id} className="h-[44px] w-24 shrink-0 rounded-full" />)}
      </div>
      <div className="surface-island w-14 shrink-0 space-y-2 overflow-hidden p-2 max-md:hidden min-[1180px]:w-[224px]">
        <Bar className="h-9 w-full" />
        <div className="hidden space-y-2 px-2 py-3 min-[1180px]:block">
          <Bar className="h-5 w-16" /><Bar className="h-3 w-32" />
        </div>
        {[1, 2, 3, 4, 5, 6].map(row => <div key={row} className="flex h-9 items-center gap-2 px-2">
          <Bar className="size-4 shrink-0" /><Bar className="hidden h-3 w-20 min-[1180px]:block" />
        </div>)}
      </div>
      <div className="surface-island min-w-0 flex-1 overflow-hidden p-4 sm:p-6 xl:p-8">
        <div className="mx-auto max-w-3xl space-y-6">
          <Bar className="h-7 w-24" /><Bar className="h-3 w-1/2" />
          <Bar className="h-16 w-full" /><Bar className="h-56 w-full" /><Bar className="h-32 w-full" />
        </div>
      </div>
    </Skeleton>
  );
  if (!assets) return <Skeleton className="min-h-0 flex-1 overflow-hidden [scrollbar-gutter:stable]">
    <LobbyCardsSkeleton />
  </Skeleton>;
  if (!isAssetLibrarySearch()) return <MaterialLibrarySkeleton />;
  return <Skeleton className="surface-island flex min-h-0 flex-1 flex-col overflow-hidden">
    <LibraryHeaderSkeleton />
    <div className="min-h-0 flex-1 overflow-hidden px-5 pt-2 md:px-7">
      <LibraryGridSkeleton type="all" />
    </div>
  </Skeleton>;
}

export function StudioLobbySkeleton({ assets, settings }: { assets?: boolean; settings?: boolean }) {
  return <div className={useGlobalShellClass()}>
    <TopBar global />
    <GlobalBodySkeleton assets={assets} settings={settings} />
  </div>;
}

export function ScriptCardsSkeleton({ diff = false }: { diff?: boolean }) {
  return <Skeleton className="space-y-3">
    {[1, 2, 3].map(row => <div key={row} className="sg-skeleton-delayed space-y-4 rounded-xl bg-muted/35 p-4 ring-1 ring-border/50">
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
      {[1, 2, 3, 4, 5].map(row => <div key={row} className="sg-skeleton-delayed space-y-2 rounded-xl px-3 py-3 first:bg-card">
        <Bar className="h-4 w-4/5" /><Bar className="h-3 w-1/2" />
      </div>)}
    </div>
    <div className="surface-island min-h-0 min-w-0 flex-1 overflow-hidden">
      <Toolbar height="h-14" />
      <div className="p-4"><ScriptCardsSkeleton diff /></div>
    </div>
  </div>;
}

export function AgentSettingsSkeleton() {
  return <Skeleton className="mx-auto flex w-full max-w-5xl flex-col gap-5">
    <div>
      <div className="mb-3 flex h-7 items-center"><Bar className="h-5 w-20" /></div>
      <div className="sg-skeleton-delayed surface-raised divide-y divide-border/60 ring-1 ring-border/60">
        {["h-8 w-48", "h-[calc(2.5rem+6px)] w-64"].map(size => (
          <div key={size} className="flex flex-col gap-3 p-4 @3xl/page:flex-row @3xl/page:items-center @3xl/page:justify-between">
            <div className="flex h-10 min-w-0 flex-col justify-center gap-2 @3xl/page:flex-1">
              <Bar className="h-3.5 w-24" /><Bar className="h-3 w-2/3" />
            </div>
            <Bar className={`max-w-full ${size}`} />
          </div>
        ))}
      </div>
    </div>
    <div className="flex items-center justify-between"><Bar className="h-5 w-28" /><Bar className="h-8 w-28" /></div>
    <div className="grid grid-cols-1 gap-4 @2xl/page:grid-cols-2">
      {[0, 1].map(id => <div key={id} className="sg-skeleton-delayed surface-raised space-y-4 p-4 ring-1 ring-border/60">
        <div className="flex h-11 items-center gap-3">
          <Bar className="size-9" />
          <div className="flex-1 space-y-2"><Bar className="h-4 w-1/3" /><Bar className="h-3 w-1/2" /></div>
        </div>
        <div className="flex items-center justify-between"><Bar className="h-3 w-1/3" /><Bar className="h-7 w-28" /></div>
      </div>)}
    </div>
  </Skeleton>;
}

export function McpServersSkeleton() {
  return <Skeleton className="sg-skeleton-delayed surface-raised flex items-center justify-between gap-3 p-4 ring-1 ring-border/60">
    <div className="flex h-11.5 flex-1 flex-col justify-center gap-2">
      <Bar className="h-4 w-1/3" /><Bar className="h-3 w-2/3" />
    </div>
    <Bar className="h-6 w-36 max-w-1/3" />
  </Skeleton>;
}

export function AgentActivitySkeleton() {
  return <Bar className="size-3 shrink-0" />;
}

export function AgentTranscriptSkeleton() {
  return <Skeleton className="min-h-0 flex-1 space-y-5 overflow-hidden p-4">
    {[1, 2].map(row => <div key={row} className="space-y-3">
      <Bar className="ml-auto h-12 w-3/4" /><Bar className="h-5 w-1/3" />
      <Bar /><Bar /><Bar className="h-3 w-2/3" />
    </div>)}
  </Skeleton>;
}

export function AgentOptionsSkeleton({ columns = 1 }: { columns?: number }) {
  return <Skeleton className="flex flex-1 gap-3 p-2">
    {Array.from({ length: columns }, (_, i) => <div key={i} className="flex-1 space-y-3">
      <Bar className="h-6 w-full" /><Bar /><Bar className="h-3 w-2/3" /><Bar />
    </div>)}
  </Skeleton>;
}

export function AgentPickerSkeleton() {
  return <Skeleton className="flex min-w-0 flex-1 gap-2"><Bar className="h-6 w-1/2" /><Bar className="h-6 w-1/4" /></Skeleton>;
}

export function AssetRowsSkeleton({ rows = 3 }: { rows?: number }) {
  return <Skeleton className="min-w-28 space-y-2">
    {Array.from({ length: rows }, (_, i) => <Bar key={i} className="h-8 w-full" />)}
  </Skeleton>;
}

export function AssetGridSkeleton({ type = "character" }: { type?: AssetSheetType }) {
  return <Skeleton className={assetGrid[type]}>
    {[1, 2, 3, 4, 5, 6].map(card => <div key={card} className="space-y-3">
      <div style={{ aspectRatio: assetAspect[type] }} className="sg-skeleton-delayed rounded-2xl bg-foreground/10" />
      <Bar className="h-4 w-2/3" /><Bar className="h-3 w-1/3" />
    </div>)}
  </Skeleton>;
}

export function ProviderRowsSkeleton({ rows = 4 }: { rows?: number }) {
  return <Skeleton className="sg-skeleton-delayed divide-y divide-border/60">
    {Array.from({ length: rows }, (_, i) => (
      <div key={i} className="flex h-16 items-center gap-3 px-4">
        <Bar className="size-4" /><Bar className="h-4 w-7 rounded-full" />
        <div className="mr-auto w-1/2 space-y-2"><Bar className="h-3.5 w-1/2" /><Bar /></div>
        <Bar className="h-6 w-14" />
      </div>
    ))}
  </Skeleton>;
}

export function CredentialRowSkeleton() {
  return <Skeleton className="flex h-20 items-center gap-2 px-4">
    <Bar className="size-6 rounded-full" />
    <div className="mr-auto w-1/2 space-y-1.5"><Bar className="h-4 w-24" /><Bar /><Bar className="h-3 w-2/3" /></div>
    <Bar className="h-8 w-20" />
  </Skeleton>;
}

export function ProviderModelsSkeleton({ actions, runningControls }: { actions?: ReactNode; runningControls?: ReactNode }) {
  return <>
    <div className="flex flex-wrap items-center gap-2">
      <Bar className="h-[calc(2rem+6px)] w-40 rounded-full" />
      <Bar className="h-[calc(2rem+6px)] w-48 rounded-full" />
      {actions ?? <Bar className="ml-auto h-8 w-44" />}
    </div>
    {runningControls ?? <Bar className="h-11" />}
    <div className="flex flex-col gap-1">
      <div className="flex h-4 items-center px-1"><Bar className="h-3 w-14" /></div>
      <div className="sg-skeleton-delayed surface-raised overflow-hidden ring-1 ring-border/60"><ProviderRowsSkeleton /></div>
    </div>
  </>;
}

export function ProviderDetailSkeleton() {
  return <Skeleton className="mx-auto flex w-full max-w-4xl flex-col gap-6 overflow-hidden px-4 pt-3 sm:px-6 xl:px-8">
    <div className="flex h-13.5 items-start gap-3">
      <Bar className="size-12" /><div className="w-1/2 space-y-2"><Bar className="h-6 w-2/3" /><Bar /></div>
    </div>
    <div className="sg-skeleton-delayed surface-raised overflow-hidden ring-1 ring-border/60">
      <div className="flex items-center justify-between border-b border-border/60 px-4 py-3.5">
        <div className="flex h-11 w-1/2 flex-col justify-between"><Bar className="h-5 w-24" /><Bar /></div>
        <Bar className="h-8 w-32" />
      </div>
      <CredentialRowSkeleton />
    </div>
    <div className="flex flex-col gap-3">
      <div className="flex items-center justify-between"><Bar className="h-10 w-32" /><Bar className="h-8 w-56" /></div>
      <ProviderModelsSkeleton />
    </div>
  </Skeleton>;
}

export function ProviderGallerySkeleton() {
  return <Skeleton className="space-y-5 overflow-hidden p-6">
    <div className="flex justify-between"><Bar className="h-9 w-1/3" /><Bar className="h-9 w-1/4" /></div>
    <Bar className="h-5 w-24" />
    <div className="grid gap-3 @xl/page:grid-cols-2 @4xl/page:grid-cols-3">
      {Array.from({ length: 15 }, (_, i) => <div key={i} className="sg-skeleton-delayed surface-raised flex items-center gap-3 p-4">
        <Bar className="size-7" /><div className="w-2/3 space-y-2"><Bar className="h-4 w-3/4" /><Bar /></div>
      </div>)}
    </div>
  </Skeleton>;
}
