import { CanvasAgentMarker } from "../agent/CanvasAgentMarker";
import { useCanvasAgentMarkers } from "../agent/useCanvasAgentMarkers";
import { useCallback, useLayoutEffect, useRef, useState, type CSSProperties } from "react";
import { episodeDisplayName } from "@/utils/episode-display";
import { useTranslation } from "react-i18next";
import { Library, Plus, Sparkles, X } from "lucide-react";
import { cn } from "cn";
import { API } from "@/api";
import { AssetPickerModal } from "@/components/assets/AssetPickerModal";
import { ASSET_SHEET_TYPE_ICON } from "@/components/assets/asset-type-icons";
import { AssetDetailEditor } from "@/components/canvas/lorebook/AssetDetailEditor";
import { AssetCreateForm } from "@/components/canvas/lorebook/AssetCreateForm";
import { Sheet, SheetContent } from "@/components/ui/sheet";
import { hasActiveAssetName } from "@/components/canvas/lorebook/assetBusyGuard";
import { markerOf, toGalleryAsset, type GalleryAssetSource } from "@/components/canvas/lorebook/gallery-model";
import { GalleryStatusMarker } from "@/components/canvas/lorebook/GalleryStatusMarker";
import { useAssetSheetStatus } from "@/components/canvas/lorebook/useAssetSheetStatus";
import { CrossfadeImage } from "@/components/studio/shared/CrossfadeImage";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { RetainedEditUnit } from "@/components/shared/edit-unit/RetainedEditUnit";
import { Button } from "@/components/ui/button";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useActiveResourceIds } from "@/stores/tasks-store";
import type { AssetSheetStatusRow, AssetSheetType, ProjectData } from "@/types";
import { assetColor } from "@/utils/asset-colors";
import { errMsg } from "@/utils/async";
import { splitDerivativeReference } from "@/utils/reference-mentions";
import { useStudio, useStudioProject } from "../studio-context";
import { parseStudioLocation, STUDIO_ASSET_TYPES } from "../studio-location";
import { entryEpisode, useStudioScrollMemory } from "../studio-store";
import { useReceiptAction } from "../useBatchReceipt";
import { EpisodeSheets } from "./EpisodeSheets";

function assetsOf(project: ProjectData, type: AssetSheetType): Record<string, GalleryAssetSource> {
  return project[`${type}s`] ?? {};
}

function AssetGroup({ type, project, rows, selected, isCurrent }: {
  isCurrent: () => boolean;
  type: AssetSheetType; project: ProjectData; rows: Map<string, AssetSheetStatusRow>; selected?: string;
}) {
  const { t } = useTranslation(["assets", "dashboard"]);
  const { location, go } = useStudio();
  const agentMarkers = useCanvasAgentMarkers();
  const projectName = location.project;
  const receiptAction = useReceiptAction();
  const active = useActiveResourceIds(type, projectName);
  const fingerprints = useProjectsStore((s) => s.getAssetFingerprint);
  const confirmLeave = useConfirmLeave();
  const [modal, setModal] = useState<"new" | "library" | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const closeCreate = () => confirmLeave(() => setModal(null));
  const assets = assetsOf(project, type);
  const items = Object.entries(assets).map(([name, value]) => toGalleryAsset(type, name, value));
  const Icon = ASSET_SHEET_TYPE_ICON[type];
  const select = (name: string) => go({ ...location, selection: { kind: "asset", asset_type: type, asset_id: name } });
  const reveal = useCallback((node: HTMLButtonElement | null) => node?.scrollIntoView({ block: "nearest" }), []);
  const importAssets = async (ids: string[]) => {
    if (submitting) return;
    const title = project.title || projectName;
    const action = receiptAction(location);
    setSubmitting(true);
    setModal(null);
    try {
      const { succeeded, skipped, failed } = await API.applyAssetsToProject({
        asset_ids: ids, target_project: projectName, conflict_policy: "skip",
      });
      const inProject = () => useProjectsStore.getState().currentProjectName === projectName;
      let scriptCancelledAfterCommit = false;
      const refresh = (succeeded.length || skipped.length) && inProject()
        ? await refreshAfterWrite(projectName, t, {
          onScriptCancelledAfterCommit: () => { scriptCancelledAfterCommit = true; },
        }) : null;
      const issues = [
        ...skipped.map(({ name }) => t("apply_skipped", { name, project: title })),
        ...failed.map(({ id, reason }) => t("import_item_failed", {
          position: ids.indexOf(id) + 1, id, reason: t([`apply_failed_${reason}`, "apply_failed_generic"]),
        })),
      ];
      const app = useAppStore.getState();
      if (isCurrent()) {
        if (issues.length) app.pushNotification(issues.join("\n"), failed.length ? "warning" : "info");
        return;
      }
      const stale = refresh === "failed" || (refresh === "cancelled" && !scriptCancelledAfterCommit && inProject());
      const results = stale ? [t("common:write_refresh_failed")] : succeeded.map(({ name }) => t("apply_success", { name, project: title }));
      // 刷新失败时 refreshAfterWrite 已提示，铃铛仍保留明细及返回入口。
      app.pushNotification([`${projectName} · ${t("sheet_project")}`, ...results, ...issues].join("\n"),
        stale || failed.length ? "warning" : "info", { action, silent: refresh === "failed" });
    } catch (error) {
      const app = useAppStore.getState();
      if (isCurrent()) app.pushToast(errMsg(error), "error");
      else app.pushNotification(`${projectName} · ${t("apply_failed", { message: errMsg(error) })}`, "error", { action });
    } finally {
      setSubmitting(false);
    }
  };
  const title = t(`dashboard:studio_agent_ref_type_${type}`);
  return (
    <section aria-label={title} className="space-y-2">
      <div className="flex items-center gap-2">
        <Icon className={cn("size-4", assetColor(type).textClass)} aria-hidden />
        <h3 className="min-w-0 flex-1 truncate text-base font-semibold">{title}
          <span className="ml-2 text-sm font-normal text-muted-foreground tabular-nums">{items.length}</span>
        </h3>
          {type !== "product" &&
            <Button variant="ghost" size="icon-sm" disabled={submitting} aria-label={t("from_library")} title={t("from_library")}
              onClick={() => confirmLeave(() => setModal("library"))}><Library aria-hidden /></Button>}
          <Button variant="outline" size="sm" disabled={submitting} onClick={() => confirmLeave(() => setModal("new"))}>
            <Plus aria-hidden />{t(`gallery_add.${type}`)}
          </Button>
      </div>
      {!items.length && <p className="border-l-2 border-border pl-3 text-sm text-muted-foreground">{t(`gallery_empty_title.${type}`)}</p>}
      <ul className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,13rem),1fr))] gap-3">
        {items.map((asset) => {
          const row = rows.get(`${type}/${asset.name}`);
          const image = row?.status !== "missing" && asset.sheetPath;
          const marker = markerOf(asset, row, hasActiveAssetName(active, asset.name));
          return (
            <li key={asset.name} className="min-w-0">
              <button type="button" ref={asset.name === selected ? reveal : undefined}
                data-asset={`${type}/${asset.name}`} aria-pressed={asset.name === selected} aria-label={asset.name} title={asset.name}
                onClick={() => select(asset.name)}
                className="bg-card flex size-full flex-col overflow-hidden rounded-xl border border-border text-left outline-none transition-colors hover:border-primary/60 focus-visible:ring-3 focus-visible:ring-ring aria-pressed:border-primary aria-pressed:ring-1 aria-pressed:ring-primary">
                <span className="relative flex aspect-video w-full items-center justify-center overflow-hidden bg-muted">
                  <CrossfadeImage src={image ? API.getFileUrl(projectName, image, fingerprints(image), { width: 640 }) : null}
                    className="object-contain" alt="" loading="lazy"
                    fallback={<Icon aria-hidden className={cn("size-9", assetColor(type).textClass)} />} />
                  <span className="absolute top-2 right-2 flex"><CanvasAgentMarker status={agentMarkers.get(`${type}/${asset.name}`)} /></span>
                  <GalleryStatusMarker marker={marker} className="absolute top-2 left-2" />
                </span>
                <span className="flex w-full flex-col gap-1 p-3">
                  <span className="truncate text-sm font-semibold">{asset.name}</span>
                  <span className="line-clamp-2 text-xs leading-relaxed text-muted-foreground wrap-anywhere">
                    {asset.description || t("no_description")}
                  </span>
                </span>
              </button>
            </li>
          );
        })}
      </ul>
      {modal === "new" && (
        <Sheet open onOpenChange={(open) => { if (!open && !submitting) closeCreate(); }}>
          <SheetContent side="right" className="data-[side=right]:w-140">
            <AssetCreateForm projectName={projectName} assetType={type} onCancel={closeCreate}
              onCreated={(name) => { setModal(null); select(name); }} onSubmittingChange={setSubmitting} />
          </SheetContent>
        </Sheet>
      )}
      {modal === "library" && type !== "product" && <AssetPickerModal type={type}
        existingNames={new Set(Object.keys(assets))} onClose={() => setModal(null)} onImport={(ids) => void importAssets(ids)} />}
    </section>
  );
}

export function AssetStage() {
  const { t } = useTranslation(["assets", "dashboard"]);
  const studio = useStudio();
  const { location, layout, go } = studio;
  // 刷新可能先卸载旧造型行。由仍在场的资产阶段核对选择，并保留最新的集和会话。
  const live = useRef<typeof studio | null>(null);
  useLayoutEffect(() => {
    live.current = studio;
    return () => { live.current = null; };
  }, [studio]);
  const project = useStudioProject();
  const { rows } = useAssetSheetStatus(location.project, !!project, "derivative_references");
  const byId = new Map(rows.map((row) => [row.unit_id, row]));
  const [scope, setScope] = useState<number>();
  const episode = project?.episodes.find(e => e.episode === scope)?.episode ?? entryEpisode(location.project, project?.episodes ?? []);
  const [batch, setBatch] = useState(false);
  const confirmLeave = useConfirmLeave();
  const scroll = useStudioScrollMemory<HTMLDivElement>("assets.grid");
  const selected = location.selection?.kind === "asset" ? location.selection : null;
  const type = selected?.asset_type ?? "character";
  const [owner, derivative] = splitDerivativeReference(selected?.asset_id ?? "");
  const generating = useActiveResourceIds(type, location.project);
  if (!project) return null;
  const assets = assetsOf(project, type);
  const asset = Object.hasOwn(assets, owner) ? assets[owner] : undefined;
  const overlay = layout.mode === "drawers";
  const close = () => go({ ...location, selection: null });
  const select = (name: string) => go({ ...location, selection: { kind: "asset", asset_type: type, asset_id: name } }, { replace: true });
  const selectLook = (look: string | null, ifSelected?: string) => {
    const current = live.current;
    const asset = current?.location.selection;
    if (!current || current.location.project !== location.project || asset?.kind !== "asset" || asset.asset_type !== "character") return;
    if (ifSelected && asset.asset_id !== `${owner}/${ifSelected}`) return;
    current.go({ ...current.location, selection: { ...asset, asset_id: look ? `${owner}/${look}` : owner } }, { replace: true });
  };
  const allowNavigation = (to: string) => {
    const url = new URL(to, window.location.href);
    const next = parseStudioLocation(url.pathname, url.search);
    return next?.project === location.project && next.view === "assets" && next.selection?.kind === "asset" &&
      next.selection.asset_type === type && splitDerivativeReference(next.selection.asset_id)[0] === owner;
  };
  const types = STUDIO_ASSET_TYPES.filter((kind) => kind !== "product" || project.content_mode === "ad" || !!Object.keys(project.products ?? {}).length);
  const available = rows.filter((row) => row.status === "current" || row.status === "stale").length;
  return (
    <>
      <main data-testid="studio-stage" inert={overlay && !!selected} className="surface-island flex min-h-0 min-w-0 flex-col overflow-hidden">
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-5 py-3">
          <div className="flex flex-wrap items-baseline gap-x-3">
            <h2 className="text-lg font-semibold">{t("sheet_project")}</h2>
            {!!rows.length && <span className="text-xs text-muted-foreground tabular-nums">{t("sheet_progress", { ready: available, total: rows.length })}</span>}
          </div>
          {episode !== null && <div className="flex items-center gap-2">
            {project.episodes.length > 1 && <select aria-label={t("dashboard:studio_episodes")} className="max-w-40 truncate rounded-lg bg-muted p-1.5 text-sm"
              value={episode} onChange={e => setScope(Number(e.target.value))}>
              {project.episodes.map(ep => <option key={ep.episode} value={ep.episode}>{episodeDisplayName(project.episodes, ep.episode, t)}</option>)}
            </select>}
            <Button size="sm" className="h-auto min-h-7 max-w-full whitespace-normal" onClick={() => confirmLeave(() => setBatch(true))}><Sparkles aria-hidden />{t("sheet_fill")}</Button></div>}
        </header>
        <div ref={scroll} className="relative min-h-0 flex-1 space-y-6 overflow-y-auto p-5">
          {types.map((kind) => <AssetGroup key={kind} type={kind} project={project} rows={byId}
            isCurrent={() => live.current?.location.project === location.project}
            selected={selected?.asset_type === kind ? owner : undefined} />)}
        </div>
        {batch && episode !== null && <EpisodeSheets key={episode} project={location.project}
          episode={episode} onClose={() => setBatch(false)} />}
      </main>
      {selected && (
        <aside data-asset={`${type}/${selected.asset_id}`} data-testid="studio-inspector" aria-label={t("dashboard:studio_inspector")}
          data-studio-drawer={overlay ? "inspector" : undefined}
          style={overlay ? { "--studio-drawer-w": `${layout.inspectorDrawerPx}px` } as CSSProperties : undefined}
          className={cn("surface-island flex min-h-0 min-w-0 flex-col overflow-hidden",
            overlay ? "absolute inset-y-(--studio-gap) right-(--studio-gap) z-10 w-(--studio-drawer-w) shadow-overlay" : "relative")}>
          <Button variant="ghost" size="icon-sm" className="absolute top-4 right-2"
            aria-label={t("dashboard:studio_inspector_close")} onClick={close}><X aria-hidden /></Button>
          <RetainedEditUnit identity={asset ? owner : ""} value={asset} message={t("editor_asset_removed")}>
            {(shown) => shown ? (
              <AssetDetailEditor key={`${type}/${owner}`} projectName={location.project} assetType={type} asset={shown}
                name={owner} onRenamed={(_, next) => select(next)}
                sheetStatus={byId.get(`${type}/${owner}`)}
                generating={hasActiveAssetName(generating, owner)}
                studio={{ byId, derivative, allowNavigation, selectLook }} />
            ) : <p className="p-5 pr-12 text-sm text-muted-foreground">{t("sheet_removed")}</p>}
          </RetainedEditUnit>
        </aside>
      )}
    </>
  );
}
