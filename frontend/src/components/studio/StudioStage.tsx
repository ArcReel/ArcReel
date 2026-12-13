import { type CSSProperties, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { X } from "lucide-react";
import { AssetStage } from "./assets/AssetStage";
import { Button } from "@/components/ui/button";
import { useStudio, useStudioProject } from "./studio-context";
import type { StudioStage } from "./studio-location";
import { useStudioStore } from "./studio-store";
import { StudioFailureCanvas } from "./StudioPendingItems";
import { StudioTopBar } from "./StudioTopBar";
import { ScriptStatus, StageHeader } from "./StageHeader";
import { WholeBook } from "./script/EpisodeSourceView";
import { ScriptEditor, ScriptInspector } from "./script/ScriptEditor";
import { useEpisodeScript } from "./shots/episode-shots";
import { ShotInspector, ShotInspectorTitle } from "./shots/ShotInspector";
import { StudioExport } from "./StudioExport";
import { ShotsStage } from "./shots/ShotsStage";

/**
 * 工作区：顶栏 + 中区（素材库 | 舞台 | 检查器）。宽度全部来自列宽方案，挂载内容不自行测量视口。
 *
 * 挂载位（下游票替换对应组件即可，壳层、列宽与导航不变）：
 * - STAGE_MOUNTS[stage].stage      舞台（脚本 C2/C5、资产 D3、分镜 D4/D5、剪辑 E3）
 * - STAGE_MOUNTS[stage].inspector  检查器内容，自行安排滚动区与底部固定区（InspectorScroll 为只需滚动的内容）。
 *                                  资产详情与网格一起挂载；分镜草稿存在检查器之外，展开或收起 Agent 时保留。
 * - STAGE_MOUNTS[stage].title      检查器标题，缺省为「检查器」。
 * - STAGE_MOUNTS.edit.bin          剪辑素材库，按 layout.bin 的 full / narrow 两种宽度排版
 * - data-studio-mount             阶段标题栏的历史、剪辑舞台的预览与导出
 * - ProjectSettingsMount           项目设置（G5）
 */
interface StageMount {
  stage: () => ReactNode;
  inspector: () => ReactNode;
  title?: () => ReactNode;
  bin?: () => ReactNode;
}

const STAGE_MOUNTS: Record<StudioStage, StageMount> = {
  script: { stage: () => <ScriptStage />, inspector: () => <InspectorScroll><ScriptInspector /></InspectorScroll> },
  assets: { stage: () => <AssetStage />, inspector: () => null },
  shots: { stage: () => <ShotsStage />, inspector: () => <ShotInspector />, title: () => <ShotInspectorTitle /> },
  edit: {
    stage: () => <EditStage />,
    inspector: () => <InspectorScroll><PendingNote name="studio_inspector" /></InspectorScroll>,
    bin: () => <EditBin />,
  },
};

function InspectorScroll({ children }: { children: ReactNode }) {
  return <div className="relative min-h-0 flex-1 overflow-y-auto p-3">{children}</div>;
}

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
          {location.stage === "assets" ? mount.stage() : (
            <>
              <main data-testid="studio-stage" data-stage-content={location.stage} className="surface-island flex min-h-0 min-w-0 flex-col overflow-hidden">
                {location.episode === null ? <NoEpisodeStage /> : mount.stage()}
              </main>
              {inspectorVisible ? <Inspector title={mount.title?.()}>{mount.inspector()}</Inspector> : null}
            </>
          )}
        </div>
      )}
      {location.stage !== "assets" && layout.mode === "drawers" && layout.inspector === "drawer" ? <InspectorOverlay title={mount.title?.()}>{mount.inspector()}</InspectorOverlay> : null}
    </div>
  );
}

function InspectorHeader({ closable, title }: { closable: boolean; title?: ReactNode }) {
  const { t } = useTranslation("dashboard");
  const setDrawerOpen = useStudioStore((s) => s.setInspectorDrawerOpen);
  return (
    <div className="flex h-10 shrink-0 items-center gap-1 border-b border-border px-3">
      {title ?? <h2 className="min-w-0 flex-1 truncate text-sm font-semibold">{t("studio_inspector")}</h2>}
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

function Inspector({ children, title }: { children: ReactNode; title?: ReactNode }) {
  const { t } = useTranslation("dashboard");
  const { layout } = useStudio();
  return (
    <aside
      aria-label={t("studio_inspector")}
      data-testid="studio-inspector"
      className="surface-island flex min-h-0 min-w-0 flex-col overflow-hidden"
    >
      <InspectorHeader closable={layout.inspectorDocked} title={title} />
      <div className="flex min-h-0 flex-1 flex-col">{children}</div>
    </aside>
  );
}

/** 视口 < 1180：检查器覆盖在舞台右侧，打开时不推开其他栏。 */
function InspectorOverlay({ children, title }: { children: ReactNode; title?: ReactNode }) {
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
      <InspectorHeader closable title={title} />
      <div className="flex min-h-0 flex-1 flex-col">{children}</div>
    </aside>
  );
}

function PendingNote({ name }: { name: string }) {
  const { t } = useTranslation("dashboard");
  return <p className="text-sm text-muted-foreground">{t("studio_mount_pending", { name: t(name) })}</p>;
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
        <WholeBook />
      </div>
    </div>
  );
}

function ScriptStage() {
  const { t } = useTranslation("dashboard");
  const result = useEpisodeScript();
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

function EditStage() {
  const { t } = useTranslation("dashboard");
  return (
    <>
      <StageHeader title={t("studio_stage_edit")}>
        <StudioExport />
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
