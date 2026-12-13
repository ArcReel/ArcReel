import { useCallback, useMemo, useState, type CSSProperties, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { X } from "lucide-react";
import { cn } from "cn";
import { enqueueProduct } from "@/actions/generation";
import { AssetEditorSheet, type AssetEditorTarget } from "@/components/canvas/lorebook/AssetEditorSheet";
import { useAssetSheetStatus, useSheetStatusByName } from "@/components/canvas/lorebook/useAssetSheetStatus";
import { isDemoProject } from "@/onboarding/demo-project";
import { useAppStore } from "@/stores/app-store";
import { useActiveResourceIds } from "@/stores/tasks-store";
import { errMsg } from "@/utils/async";
import { Button } from "@/components/ui/button";
import { normalizeScriptFile, shouldLoadEpisodeScript, useProjectsStore } from "@/stores/projects-store";
import { listEpisodeItems } from "@/utils/episode-item";
import { splitDerivativeReference } from "@/utils/reference-mentions";
import { useStudio, useStudioProject } from "./studio-context";
import { buildStudioPath, STUDIO_ASSET_TYPES, type StudioStage } from "./studio-location";
import { useStudioScrollMemory, useStudioStore } from "./studio-store";
import { StudioFailureCanvas } from "./StudioPendingItems";
import { StudioTopBar } from "./StudioTopBar";
import { WholeBook } from "./script/EpisodeSourceView";
import { ScriptEditor, ScriptInspector } from "./script/ScriptEditor";

/**
 * 工作区：顶栏 + 中区（素材库 | 舞台 | 检查器）。宽度全部来自列宽方案，挂载内容不自行测量视口。
 *
 * 挂载位（下游票替换对应组件即可，壳层、列宽与导航不变）：
 * - STAGE_MOUNTS[stage].stage      舞台（脚本 C2/C5、资产 D3、分镜 D4/D5、剪辑 E3）
 * - STAGE_MOUNTS[stage].inspector  检查器内容（标题区与关闭按钮由壳层提供）
 * - STAGE_MOUNTS.edit.bin          剪辑素材库，按 layout.bin 的 full / narrow 两种宽度排版
 * - data-studio-mount             阶段标题栏的历史、剪辑舞台的预览与导出
 * - ProjectSettingsMount           项目设置（G5）
 */
interface StageMount {
  stage: () => ReactNode;
  inspector: () => ReactNode;
  bin?: () => ReactNode;
}

const STAGE_MOUNTS: Record<StudioStage, StageMount> = {
  script: { stage: () => <ScriptStage />, inspector: () => <ScriptInspector /> },
  assets: { stage: () => <AssetsStage />, inspector: () => <AssetInspector /> },
  shots: { stage: () => <ShotsStage />, inspector: () => <ShotInspector /> },
  edit: { stage: () => <EditStage />, inspector: () => <PendingNote name="studio_inspector" />, bin: () => <EditBin /> },
};

export function StudioWorkArea() {
  const { t } = useTranslation("dashboard");
  const { location, layout } = useStudio();
  const mount = STAGE_MOUNTS[location.stage];
  const inspectorVisible = layout.inspectorPx > 0;
  const innerVars = {
    "--studio-inner": [layout.binPx ? `${layout.binPx}px` : null, "minmax(0,1fr)", inspectorVisible ? `${layout.inspectorPx}px` : null]
      .filter(Boolean)
      .join(" "),
  } as CSSProperties;

  return (
    <div data-testid="studio-workarea" className="flex min-h-0 min-w-0 flex-col gap-(--studio-gap)">
      <StudioTopBar />
      {location.view === "settings" ? (
        <main data-testid="studio-stage" className="surface-island min-h-0 flex-1 relative overflow-y-auto p-6">
          <ProjectSettingsMount />
        </main>
      ) : (
        <div style={innerVars} className="grid min-h-0 flex-1 grid-cols-(--studio-inner) gap-(--studio-gap)">
          {layout.binPx > 0 && mount.bin ? (
            <aside
              aria-label={t("studio_bin")}
              data-testid="studio-bin"
              data-state={layout.bin}
              className="surface-island min-h-0 overflow-x-hidden relative overflow-y-auto p-2"
            >
              {mount.bin()}
            </aside>
          ) : null}
          <main data-testid="studio-stage" className="surface-island flex min-h-0 min-w-0 flex-col overflow-hidden">
            {location.episode === null ? <NoEpisodeStage /> : mount.stage()}
          </main>
          {inspectorVisible ? <Inspector>{mount.inspector()}</Inspector> : null}
        </div>
      )}
      {layout.mode === "drawers" && layout.inspector === "drawer" ? <InspectorOverlay>{mount.inspector()}</InspectorOverlay> : null}
    </div>
  );
}

function InspectorHeader({ closable }: { closable: boolean }) {
  const { t } = useTranslation("dashboard");
  const setDrawerOpen = useStudioStore((s) => s.setInspectorDrawerOpen);
  return (
    <div className="flex h-10 shrink-0 items-center gap-1 border-b border-border px-3">
      <h2 className="min-w-0 flex-1 truncate text-sm font-semibold">{t("studio_inspector")}</h2>
      {closable ? (
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label={t("studio_inspector_close")}
          title={t("studio_inspector_close")}
          onClick={() => setDrawerOpen(false)}
        >
          <X aria-hidden />
        </Button>
      ) : null}
    </div>
  );
}

function Inspector({ children }: { children: ReactNode }) {
  const { t } = useTranslation("dashboard");
  const { layout } = useStudio();
  return (
    <aside
      aria-label={t("studio_inspector")}
      data-testid="studio-inspector"
      className="surface-island flex min-h-0 min-w-0 flex-col overflow-hidden"
    >
      <InspectorHeader closable={layout.inspectorDocked} />
      <div className="min-h-0 flex-1 relative overflow-y-auto p-3">{children}</div>
    </aside>
  );
}

/** 视口 < 1180：检查器覆盖在舞台右侧，打开时不推开其他栏。 */
function InspectorOverlay({ children }: { children: ReactNode }) {
  const { t } = useTranslation("dashboard");
  const { layout } = useStudio();
  const open = useStudioStore((s) => s.inspectorDrawerOpen);
  if (!open) return null;
  return (
    <aside
      aria-label={t("studio_inspector")}
      data-testid="studio-inspector"
      data-studio-drawer="inspector"
      data-overlay="true"
      style={{ "--studio-drawer-w": `${layout.inspectorDrawerPx}px` } as CSSProperties}
      className="surface-island absolute inset-y-(--studio-gap) right-(--studio-gap) z-sticky flex w-(--studio-drawer-w) flex-col overflow-hidden shadow-overlay"
    >
      <InspectorHeader closable />
      <div className="min-h-0 flex-1 relative overflow-y-auto p-3">{children}</div>
    </aside>
  );
}

function PendingNote({ name }: { name: string }) {
  const { t } = useTranslation("dashboard");
  return <p className="text-sm text-muted-foreground">{t("studio_mount_pending", { name: t(name) })}</p>;
}

function StageHeader({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="flex h-11 shrink-0 items-center gap-2 border-b border-border px-4">
      <h2 className="min-w-0 flex-1 truncate text-sm font-semibold">{title}</h2>
      <div data-studio-mount="history" className="empty:hidden" />
      {children}
    </div>
  );
}

function NoEpisodeStage() {
  const { t } = useTranslation("dashboard");
  const project = useStudioProject();
  // 加载中和即将跳到首集的项目都不应读取整本余段。
  if (!project || project.episodes.length || project.content_mode === "ad") return null;
  return (
    <div className="relative min-h-0 flex-1 overflow-y-auto p-6">
      <div className="mx-auto max-w-2xl space-y-4">
        <p className="font-medium">{t("studio_episode_empty_title")}</p>
        <WholeBook empty />
      </div>
    </div>
  );
}

type EpisodeShots = { shots: ReturnType<typeof listEpisodeItems> } & (
  | { status: "loading" | "missing" | "ready" }
  | { status: "error"; retry: () => void }
);

/** 只读当前集投影，用户明确重试时才重新请求绑定的脚本。 */
function useEpisodeShots(): EpisodeShots {
  const { location } = useStudio();
  const project = useStudioProject();
  const episode = project?.episodes.find((entry) => entry.episode === location.episode);
  const file = normalizeScriptFile(episode?.script_file);
  const script = useProjectsStore((s) => (file ? s.currentScripts[file] : undefined));
  const activeStatus = useProjectsStore(({ activeEpisodeScript: active }) => {
    if (active.projectName !== location.project || active.episode !== location.episode) return null;
    return active.scriptFile === null || active.scriptFile === file ? active.status : null;
  });
  const shots = useMemo(() => listEpisodeItems(script), [script]);
  if (!project || (!project.status && episode && episode.script_status === undefined)) {
    return { status: "loading", shots: [] };
  }
  // 无稿时，投影加载器会清空活动脚本，不会再发起脚本请求。
  if (!episode || !file || !shouldLoadEpisodeScript(episode)) {
    return { status: "missing", shots: [] };
  }
  if (activeStatus === "missing") return { status: "missing", shots: [] };
  if (activeStatus === "error") {
    return {
      status: "error",
      shots: [],
      retry: () => void useProjectsStore.getState().loadEpisodeScript(location.project, episode.episode, file),
    };
  }
  if (!script || script.episode !== location.episode) return { status: "loading", shots: [] };
  return { status: "ready", shots };
}

function ScriptStatus(result: EpisodeShots) {
  const { t } = useTranslation("dashboard");
  const { status, shots } = result;
  if (status === "error") {
    return (
      <div className="flex items-center gap-2">
        <span role="alert" className="text-sm text-destructive">{t("studio_script_load_failed")}</span>
        <Button variant="outline" size="sm" onClick={result.retry}>{t("common:retry")}</Button>
      </div>
    );
  }
  if (status === "loading") return <p className="text-sm text-muted-foreground">{t("studio_script_loading")}</p>;
  if (status === "missing") return <p className="text-sm text-muted-foreground">{t("studio_script_missing")}</p>;
  return <p className="text-sm text-muted-foreground tabular-nums">{t("studio_shots_count", { count: shots.length })}</p>;
}

function ScriptStage() {
  const { t } = useTranslation("dashboard");
  const result = useEpisodeShots();
  const { location } = useStudio();
  return (
    <>
      <StageHeader title={t("studio_stage_script")}>
        <ScriptStatus {...result} />
      </StageHeader>
      {location.episode !== null && <ScriptEditor key={JSON.stringify([location.project,location.episode])} episode={location.episode} status={result.status}/>}
    </>
  );
}

function ShotsStage() {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const result = useEpisodeShots();
  const { status, shots } = result;
  const scrollKey = `shots.list:${location.episode}`;
  const scrollRef = useStudioScrollMemory<HTMLDivElement>(shots.length ? scrollKey : null);
  const selected = location.selection?.kind === "shot" ? location.selection.shot_id : null;
  const pendingShotHref = useStudioStore((s) => s.pendingShotHref);
  const revealShot = useCallback((button: HTMLButtonElement | null) => {
    const store = useStudioStore.getState();
    if (!button || store.pendingShotHref !== buildStudioPath(location)) return;
    // 返回时脚本可能仍在加载。新目标就绪后，旧位置不能再覆盖此次定位。
    store.consumePendingScroll(scrollKey);
    store.setPendingShotHref(null);
    button.scrollIntoView({ block: "nearest" });
  }, [location, scrollKey]);
  return (
    <>
      <StageHeader title={t("studio_stage_shots")}>
        <ScriptStatus {...result} />
      </StageHeader>
      {status === "missing" || status === "error" || (status === "ready" && !shots.length) ? (
        <StudioFailureCanvas scriptOnly />
      ) : null}
      <div ref={scrollRef} data-testid="studio-shot-list" className="min-h-0 flex-1 relative overflow-y-auto p-3">
        {status === "ready" ? (
          <ul className="grid grid-cols-[repeat(auto-fill,minmax(9rem,1fr))] gap-2">
            {shots.map((shot) => (
              <li key={shot.id}>
                <button
                  ref={pendingShotHref && shot.id === selected ? revealShot : undefined}
                  type="button"
                  aria-pressed={shot.id === selected}
                  onClick={() => go({ ...location, selection: { kind: "shot", shot_id: shot.id } })}
                  className={cn(
                    "surface-raised flex w-full flex-col gap-1 p-2 text-left text-sm outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
                    shot.id === selected && "ring-2 ring-primary",
                  )}
                >
                  <span className="font-mono text-xs font-semibold">{shot.id}</span>
                  <span className="line-clamp-2 text-xs text-muted-foreground">{shot.excerpt}</span>
                </button>
              </li>
            ))}
          </ul>
        ) : null}
      </div>
    </>
  );
}

function ShotInspector() {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  if (location.selection?.kind !== "shot") return <p className="text-sm text-muted-foreground">{t("studio_shot_pick")}</p>;
  return (
    <>
      <p className="mb-2 font-mono text-sm font-semibold">{t("studio_shot_title", { id: location.selection.shot_id })}</p>
      <PendingNote name="studio_inspector" />
    </>
  );
}

function AssetsStage() {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const project = useStudioProject();
  const [target, setTarget] = useState<AssetEditorTarget | null>(null);
  const canAddProduct = project?.content_mode === "ad" && !isDemoProject(location.project);
  const status = useAssetSheetStatus(location.project, !!target);
  const products = useSheetStatusByName(status, "product");
  const generating = useActiveResourceIds("product", location.project);
  const selected = location.selection?.kind === "asset" ? location.selection : null;
  const owner = selected && splitDerivativeReference(selected.asset_id)[0];
  const assets = STUDIO_ASSET_TYPES.flatMap((type) => {
    const group = type === "character" ? project?.characters : type === "scene" ? project?.scenes : type === "prop" ? project?.props : project?.products;
    return Object.keys(group ?? {}).map((id) => ({ type, id }));
  });
  return (
    <>
      <StageHeader title={t("studio_stage_assets")}>
        {canAddProduct && (
          <Button size="sm" onClick={() => setTarget({ mode: "create" })}>{t("assets:gallery_add.product")}</Button>
        )}
      </StageHeader>
      {target && (
        <AssetEditorSheet
          projectName={location.project}
          assetType="product"
          assets={project?.products ?? {}}
          target={target}
          onTargetChange={setTarget}
          statusByName={products}
          generatingNames={generating}
          readOnly={isDemoProject(location.project)}
          onGenerate={async (name) => {
            try {
              await enqueueProduct(location.project, name);
            } catch (error) {
              useAppStore.getState().pushToast(t("submit_failed", { message: errMsg(error) }), "error");
            }
          }}
        />
      )}
      <div className="min-h-0 flex-1 relative overflow-y-auto p-3">
        {assets.length === 0 ? (canAddProduct
          ? <p className="text-sm text-muted-foreground">{t("assets:gallery_empty_title.product")}</p>
          : <PendingNote name="studio_stage_assets" />) : null}
        <ul className="grid grid-cols-[repeat(auto-fill,minmax(9rem,1fr))] gap-2">
          {assets.map((asset) => {
            const active = selected?.asset_type === asset.type && owner === asset.id;
            return (
              <li key={`${asset.type}:${asset.id}`}>
                <button
                  type="button"
                  aria-pressed={active}
                  onClick={() => {
                    if (asset.type === "product") setTarget({ mode: "edit", name: asset.id });
                    go({ ...location, selection: { kind: "asset", asset_type: asset.type, asset_id: asset.id } });
                  }}
                  className={cn(
                    "surface-raised w-full truncate p-2 text-left text-sm outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
                    active && "ring-2 ring-primary",
                  )}
                >
                  {asset.id}
                </button>
              </li>
            );
          })}
        </ul>
      </div>
    </>
  );
}

function AssetInspector() {
  const project = useStudioProject();
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  if (location.selection?.kind !== "asset") return <p className="text-sm text-muted-foreground">{t("studio_asset_pick")}</p>;
  return (
    <>
      <p className="mb-2 truncate text-sm font-semibold">{location.selection.asset_id}</p>
      {location.selection.asset_type === "product"
        ? <p className="whitespace-pre-wrap text-sm">{project?.products?.[location.selection.asset_id]?.description}</p>
        : <PendingNote name="studio_inspector" />}
    </>
  );
}

function EditStage() {
  const { t } = useTranslation("dashboard");
  return (
    <>
      <StageHeader title={t("studio_stage_edit")}>
        <div data-studio-mount="export" className="empty:hidden" />
      </StageHeader>
      <div className="flex min-h-0 flex-1 flex-col gap-3 p-3">
        <div data-studio-mount="preview" className="surface-media aspect-video max-h-[60%] w-full rounded-lg" />
        <StudioFailureCanvas />
      </div>
    </>
  );
}

function EditBin() {
  const { t } = useTranslation("dashboard");
  const { layout } = useStudio();
  return layout.bin === "narrow" ? (
    <h2 className="sr-only">{t("studio_bin")}</h2>
  ) : (
    <>
      <h2 className="mb-2 truncate text-sm font-semibold">{t("studio_bin")}</h2>
      <PendingNote name="studio_bin" />
    </>
  );
}

function ProjectSettingsMount() {
  const { t } = useTranslation("dashboard");
  return (
    <>
      <h1 className="mb-2 text-lg font-semibold">{t("studio_project_settings")}</h1>
      <PendingNote name="studio_project_settings" />
    </>
  );
}
