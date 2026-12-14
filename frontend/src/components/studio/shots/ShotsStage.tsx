import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent } from "react";
import { useTranslation } from "react-i18next";
import { Expand, LayoutGrid } from "lucide-react";
import { cn } from "cn";
import { API } from "@/api";
import { episodesApi } from "@/api/episodes";
import { ScriptEditCommandError } from "@/api/errors";
import { CrossfadeImage } from "@/components/canvas/shared/CrossfadeImage";
import { refreshAfterWrite } from "@/components/canvas/shared/refreshAfterWrite";
import { useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { SortableHandle, SortableItem, SortableList, type SortableMove } from "@/components/shared/sortable/SortableList";
import { Button } from "@/components/ui/button";
import { ButtonGroup } from "@/components/ui/button-group";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { errMsg } from "@/utils/async";
import { useStudio, useStudioProject } from "../studio-context";
import { buildStudioPath } from "../studio-location";
import { useStudioScrollMemory, useStudioStore } from "../studio-store";
import { StudioFailureCanvas } from "../StudioPendingItems";
import { ScriptStatus, StageHeader } from "../StageHeader";
import {
  isFiltered,
  matchesShot,
  useEpisodeScript,
  videoResource,
  useShotsView,
  type EpisodeScriptRead,
  type ShotFacts,
} from "./episode-shots";
import { discardShotDraft, isDirty, isShotDraftPending, saveShotDraft, settleWrittenDraft, shotDraftKey, useShotDrafts, type ShotTarget } from "./shot-draft";
import { ShotFilterControls } from "./ShotFilter";
import { ShotGrid } from "./ShotGrid";
import { ShotClip, ShotViewer, useVersions, VersionReadFailure } from "./ShotViewer";

const STRIP_KEY = "arcreel_studio_strip_size";
const STRIP_SIZES = ["auto", "s", "m", "l"] as const;
type StripSize = (typeof STRIP_SIZES)[number];
/** 缩略图高度（rem），随根字号在 1700、2200 两档自动放大。 */
const STRIP_REM = { s: 3.5, m: 5, l: 7 } as const;
/** 竖屏缩略图也要放得下完整镜号。 */
const STRIP_MIN_W = 4.5;

function readStripSize(): StripSize {
  const value = typeof localStorage === "undefined" ? null : localStorage.getItem(STRIP_KEY);
  return STRIP_SIZES.includes(value as StripSize) ? (value as StripSize) : "auto";
}

function typing(target: EventTarget | null) {
  return target instanceof HTMLElement && (target.isContentEditable || !!target.closest("input, textarea, select, [role=combobox]"));
}

export function ShotsStage() {
  const { t } = useTranslation("dashboard");
  const read = useEpisodeScript();
  const [view, updateView] = useShotsView();
  useShotDraftGuard(read);
  const { location: { review }, appLinkId } = useStudio();
  const videoRef = useRef<HTMLVideoElement>(null);
  const pendingStart = useRef<string | null>(null);
  const target = review?.target;
  const start = review?.time;
  const ready = read.status === "ready";
  const covered = view.grid || view.viewing;

  // 只在收到新的审片定位时让出舞台。开关会话和刷新脚本都不应打断后续操作。
  useLayoutEffect(() => {
    pendingStart.current = start ?? null;
    if (target) updateView({ grid: false, viewing: false });
  }, [appLinkId, target, start, updateView]);

  useLayoutEffect(() => {
    if (covered || !ready || pendingStart.current === null) return;
    // 一个请求只交给当时的片段一次，收起遮罩或稍后生成新版本时不重播。
    const time = Number(pendingStart.current);
    pendingStart.current = null;
    const element = videoRef.current;
    if (!element || document.hidden) return;
    // 元数据就绪前先设起播位置，放大时也能接手这个时间。遮挡只取消自动播放。
    element.currentTime = time;
    const play = () => {
      if (videoRef.current !== element || document.hidden) return;
      void element.play().catch(() => {});
    };
    if (element.readyState >= HTMLMediaElement.HAVE_METADATA) return play();
    element.addEventListener("loadedmetadata", play, { once: true });
    const cancel = () => element.removeEventListener("loadedmetadata", play);
    document.addEventListener("visibilitychange", cancel, { once: true });
    return () => {
      document.removeEventListener("visibilitychange", cancel);
      cancel();
    };
  }, [appLinkId, target, start, ready, covered]);

  // Alt+G 打开全集网格；Esc 先退出选择再关网格。弹窗内的按键交给弹窗自己处理。
  useEffect(() => {
    const onKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.isComposing) return;
      // 弹窗、下拉与菜单里的 Esc 只关它们自己，不连带退出选择或关掉网格。
      if (event.target instanceof Element && event.target.closest("[role=dialog], [role=alertdialog], [role=listbox], [role=menu], [aria-expanded=true]")) return;
      if (event.key === "Escape" && !event.altKey && view.grid) {
        event.preventDefault();
        updateView(view.selecting ? { selecting: false, picked: [] } : { grid: false });
      } else if (event.altKey && event.code === "KeyG" && !event.shiftKey && !event.repeat && !typing(event.target) && read.shots.length) {
        event.preventDefault();
        updateView(view.grid ? { grid: false, selecting: false, picked: [] } : { grid: true });
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [read.shots.length, updateView, view.grid, view.selecting]);

  const empty = read.status === "missing" || read.status === "error" || (read.status === "ready" && !read.shots.length);
  return (
    <>
      <StageHeader title={t("studio_stage_shots")}>
        <ScriptStatus status={read.status} shots={read.shots} retry={read.retry} />
        {read.shots.length > 0 && (
          <Button size="sm" variant={view.grid ? "secondary" : "outline"} aria-pressed={view.grid} aria-keyshortcuts="Alt+G" title={t("shots_grid_shortcut")}
            onClick={() => updateView(view.grid ? { grid: false, selecting: false, picked: [] } : { grid: true })}>
            <LayoutGrid aria-hidden />{t("shots_grid_open")}
          </Button>
        )}
      </StageHeader>
      {empty ? <StudioFailureCanvas scriptOnly /> : null}
      {read.status === "ready" && read.shots.length > 0 && (
        <div className="relative flex min-h-0 flex-1 flex-col">
          {/* 全集网格只盖住舞台；被盖住的预览与胶片条保留滚动位置，但不可聚焦。 */}
          <div inert={view.grid} className="contents">
            <ShotPreview read={read} videoRef={videoRef} />
            <ShotStrip read={read} />
          </div>
          {view.grid && <ShotGrid read={read} />}
        </div>
      )}
      {view.viewing && read.status === "ready" && <ShotViewer read={read} previewRef={videoRef} onClose={() => updateView({ viewing: false })} />}
    </>
  );
}

/** 未保存的单镜草稿：换镜、切阶段或离开前统一询问保存或放弃；只改会话的地址变化不拦。 */
function useShotDraftGuard(read: EpisodeScriptRead) {
  const { location } = useStudio();
  const id = location.selection?.kind === "shot" ? location.selection.shot_id : null;
  const { file, kind } = read;
  const episode = location.episode;
  const project = location.project;
  const target = useMemo<ShotTarget | null>(
    () => (id && file && episode !== null ? { project, episode, file, kind, id } : null),
    [project, episode, file, kind, id],
  );
  const draft = useShotDrafts((s) => (target ? s.drafts[shotDraftKey(target)] : undefined));
  const save = useCallback(() => (target ? saveShotDraft(target) : Promise.resolve(true)), [target]);
  const discard = useCallback(() => {
    if (target) discardShotDraft(target);
  }, [target]);
  const allowNavigation = useCallback(
    (to: string) => {
      const here = new URL(buildStudioPath(location), window.location.origin);
      const next = new URL(to, here);
      if (next.origin !== here.origin || next.pathname !== here.pathname) return false;
      return next.searchParams.get("shot") === here.searchParams.get("shot");
    },
    [location],
  );
  // 回执只确认写入。刷新失败时保留挂起的导航，手动重读或后台读到新修订后再检查有无后续输入。
  useLeaveGuard({ dirty: isDirty(draft), saving: isShotDraftPending(draft), save, discard, allowNavigation });
  // 写入后刷新失败的草稿：别处刷新读到写入后的修订时撤掉。
  const revision = read.revision;
  useEffect(() => {
    if (target) settleWrittenDraft(target, revision);
  }, [target, revision, draft?.written]);
}

function ShotPreview({ read, videoRef }: { read: EpisodeScriptRead; videoRef: React.RefObject<HTMLVideoElement | null> }) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const [view, updateView, selectPreview] = useShotsView();
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);
  const id = location.selection?.kind === "shot" ? location.selection.shot_id : null;
  const shot = id ? read.shots.find((item) => item.id === id) : undefined;
  const reference = read.kind === "video_units";
  const video = reference || view.preview === "video";
  const media = video ? shot?.video : shot?.image;
  const url = media ? API.getFileUrl(location.project, media, fingerprint(media)) : null;
  // 没有当前片段时看一眼版本列表：已付费但未选为当前的片段不能显示成「还没有视频」。
  const history = useVersions(location.project, videoResource(read.kind), video && shot && !shot.video ? shot.id : null);
  const unselected = history.list?.[0];
  return (
    <div className="relative flex min-h-0 flex-1 flex-col gap-2 p-3">
      <div className="flex shrink-0 items-center gap-2">
        {!reference && <ButtonGroup aria-label={t("shots_preview_media")}>
          {(["image", "video"] as const).map((kind) => (
            <Button key={kind} size="sm" variant={video === (kind === "video") ? "secondary" : "ghost"} aria-pressed={video === (kind === "video")}
              onClick={() => selectPreview(kind)}>
              {t(kind === "image" ? "shots_preview_image" : "shots_preview_video")}
            </Button>
          ))}
        </ButtonGroup>}
        {shot && (
          <span className="min-w-0 truncate text-sm">
            <span className="font-mono font-semibold">{shot.id}</span>
          </span>
        )}
      </div>
      <div data-preview-shot={shot?.id} className="surface-media relative flex min-h-0 flex-1 items-center justify-center overflow-hidden rounded-lg">
        {!shot ? (
          <p className="p-4 text-sm">{t("studio_shot_pick")}</p>
        ) : url && video ? (
          <ShotClip src={url} videoRef={videoRef} covered={view.grid || view.viewing} />
        ) : url ? (
          <CrossfadeImage src={url} alt={shot.id} className="object-contain" fallback={null} />
        ) : video && history.retry ? (
          <VersionReadFailure retry={history.retry} />
        ) : video && !history.list ? (
          <p role="status">{t("common:loading")}</p>
        ) : unselected ? (
          <div className="space-y-2 p-4 text-center text-sm">
            <p>{t("shots_video_unselected", { version: unselected.version })}</p>
            <Button size="sm" variant="outline" onClick={() => updateView({ viewing: true })}>{t("shots_video_history")}</Button>
          </div>
        ) : (
          <p className="line-clamp-6 max-w-prose p-4 text-sm wrap-anywhere">
            {t(video ? "shots_no_video" : "shots_no_image")}
            {shot.excerpt ? ` · ${shot.excerpt}` : ""}
          </p>
        )}
        {shot && (shot.image || shot.video || unselected) && (
          <Button size="sm" variant="secondary" className="glass-media absolute top-2 right-2"
            aria-label={t("shots_view_short")} title={t("shots_view_short")} onClick={() => updateView({ viewing: true })}>
            <Expand aria-hidden />
          </Button>
        )}
      </div>
    </div>
  );
}

function ShotStrip({ read }: { read: EpisodeScriptRead }) {
  const { t } = useTranslation("dashboard");
  const { location, layout, go } = useStudio();
  const project = useStudioProject();
  const [view] = useShotsView();
  const [size, setSize] = useState<StripSize>(readStripSize);
  const [moving, setMoving] = useState(false);
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);
  const selected = location.selection?.kind === "shot" ? location.selection.shot_id : null;
  const filtered = isFiltered(view);
  const visible = read.shots.filter((shot) => matchesShot(shot, view));
  const scrollKey = `shots.strip:${location.episode}`;
  const ready = visible.length > 0;
  const container = useRef<HTMLDivElement | null>(null);
  // 选中镜头不在视野时滚进来：深链、刷新后格子就绪时一次，之后每次换镜一次。
  // 先于滚动记忆运行，返回原处与「查看镜头」定位由各自的滚动接管。
  const selectedVisible = visible.some((shot) => shot.id === selected);
  useLayoutEffect(() => {
    const box = container.current;
    if (!selected || !selectedVisible || !box) return;
    const store = useStudioStore.getState();
    if (store.pendingShotHref || store.pendingScroll[scrollKey]) return;
    const tile = box.querySelector<HTMLElement>(`[data-shot-id="${CSS.escape(selected)}"]`);
    if (!tile) return;
    const outer = box.getBoundingClientRect();
    const inner = tile.getBoundingClientRect();
    if (inner.left >= outer.left && inner.right <= outer.right) return;
    box.scrollTo({ left: box.scrollLeft + inner.left - outer.left - (outer.width - inner.width) / 2 });
  }, [selected, selectedVisible, scrollKey]);
  const remember = useStudioScrollMemory<HTMLDivElement>(ready ? scrollKey : null);
  const scrollRef = useCallback((element: HTMLDivElement | null) => {
    container.current = element;
    remember(element);
  }, [remember]);
  // 鼠标竖向滚轮也能横滚胶片条；触控板横向手势照常。
  useEffect(() => {
    const box = container.current;
    if (!box || !ready) return;
    const onWheel = (event: WheelEvent) => {
      if (Math.abs(event.deltaY) <= Math.abs(event.deltaX) || box.scrollWidth <= box.clientWidth) return;
      const delta = event.deltaMode === WheelEvent.DOM_DELTA_LINE ? event.deltaY * 16 : event.deltaY;
      const room = delta > 0 ? box.scrollWidth - box.clientWidth - box.scrollLeft : box.scrollLeft;
      if (room <= 0) return;
      event.preventDefault();
      box.scrollLeft += delta;
    };
    box.addEventListener("wheel", onWheel, { passive: false });
    return () => box.removeEventListener("wheel", onWheel);
  }, [ready]);
  const pendingShotHref = useStudioStore((s) => s.pendingShotHref);
  const effective = size === "auto" ? (layout.stagePx >= 1100 ? "l" : layout.stagePx >= 700 ? "m" : "s") : size;
  const ratio = project?.aspect_ratio === "9:16" ? 9 / 16 : 16 / 9;
  // 排序只在未筛选、非选择态、读到修订时开放，鼠标与键盘一起禁用。
  const sortDisabled = filtered || view.selecting || moving || read.revision === null;

  const revealShot = useCallback(
    (button: HTMLButtonElement | null) => {
      const store = useStudioStore.getState();
      if (!button || store.pendingShotHref !== buildStudioPath(location)) return;
      // 返回时脚本可能仍在加载。新目标就绪后，旧位置不能再覆盖此次定位。
      store.consumePendingScroll(scrollKey);
      store.setPendingShotHref(null);
      button.scrollIntoView({ block: "nearest", inline: "nearest" });
    },
    [location, scrollKey],
  );
  const select = (id: string) => go({ ...location, selection: { kind: "shot", shot_id: id } });

  const move = async ({ id, to, ids }: SortableMove<string>) => {
    if (read.revision === null || !read.file || location.episode === null) return;
    setMoving(true);
    try {
      await episodesApi.editScriptBatch(location.project, {
        episode: location.episode,
        expected_script_file: read.file,
        expected_revision: read.revision,
        operations: [{ op: "move_after", id, after_id: to > 0 ? ids[to - 1] : null }],
      });
    } catch (error) {
      const conflict = error instanceof ScriptEditCommandError && error.result.problems.some((p) => p.code === "revision_conflict");
      useAppStore.getState().pushToast(
        conflict && error instanceof ScriptEditCommandError
          ? t("script_conflict", { number: error.result.revision, ids: [...new Set(error.result.changes?.flatMap((row) => row.changed_ids))].join(", ") })
          : errMsg(error),
        conflict ? "warning" : "error",
      );
    } finally {
      await refreshAfterWrite(location.project, t, { scope: { episodes: [location.episode] } });
      setMoving(false);
    }
  };

  const onKey = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    const next = visible[index + step];
    if (!step || !next) return;
    event.preventDefault();
    select(next.id);
    const list = event.currentTarget.closest("ul");
    requestAnimationFrame(() => list?.querySelector<HTMLButtonElement>(`[data-shot-id="${CSS.escape(next.id)}"]`)?.focus());
  };

  const vars = { "--strip-h": `${STRIP_REM[effective]}rem`, "--strip-w": `${Math.max(STRIP_REM[effective] * ratio, STRIP_MIN_W)}rem` } as CSSProperties;
  return (
    <section aria-label={t("shots_strip")} data-testid="shot-strip" className="glass-surface shrink-0 border-t border-border">
      <div className="flex flex-wrap items-center gap-2 px-3 pt-2">
        <ShotFilterControls reference={read.kind === "video_units"} total={read.shots.length} shown={visible.length} />
        <ButtonGroup aria-label={t("shots_strip_size")} className="ml-auto">
          {STRIP_SIZES.map((option) => (
            <Button key={option} size="xs" variant={size === option ? "secondary" : "ghost"} aria-pressed={size === option}
              onClick={() => {
                localStorage.setItem(STRIP_KEY, option);
                setSize(option);
              }}>
              {t(`shots_strip_${option}`)}
            </Button>
          ))}
        </ButtonGroup>
      </div>
      <div ref={scrollRef} data-testid="shot-strip-scroll" style={vars} className="relative overflow-x-auto overflow-y-hidden px-3 py-2">
        {visible.length === 0 ? (
          <p className="py-2 text-sm text-muted-foreground">{t("shots_no_results")}</p>
        ) : (
          <SortableList ids={visible.map((shot) => shot.id)} orientation="horizontal" disabled={sortDisabled}
            getName={(id) => id} onMove={(next) => void move(next)}>
            <ul className="flex w-max gap-2">
              {visible.map((shot, index) => (
                <SortableItem key={shot.id} id={shot.id} className="shrink-0">
                  <StripTile shot={shot} selected={shot.id === selected} sortable={!sortDisabled}
                    thumb={shot.thumbnail ? API.getFileUrl(location.project, shot.thumbnail, fingerprint(shot.thumbnail), { width: 320 }) : null}
                    buttonRef={pendingShotHref && shot.id === selected ? revealShot : undefined}
                    onSelect={() => select(shot.id)} onKeyDown={(event) => onKey(event, index)} />
                </SortableItem>
              ))}
            </ul>
          </SortableList>
        )}
      </div>
    </section>
  );
}

function StripTile({ shot, selected, sortable, thumb, buttonRef, onSelect, onKeyDown }: {
  shot: ShotFacts;
  selected: boolean;
  sortable: boolean;
  thumb: string | null;
  buttonRef?: (button: HTMLButtonElement | null) => void;
  onSelect: () => void;
  onKeyDown: (event: KeyboardEvent<HTMLButtonElement>) => void;
}) {
  const { t } = useTranslation("dashboard");
  return (
    <div className="relative">
      <button
        ref={buttonRef}
        type="button"
        data-shot-id={shot.id}
        aria-pressed={selected}
        aria-label={shot.id}
        title={shot.excerpt ? `${shot.id} · ${shot.excerpt}` : shot.id}
        onClick={onSelect}
        onKeyDown={onKeyDown}
        className={cn(
          "flex w-(--strip-w) flex-col overflow-hidden rounded-md border border-border bg-card text-left outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
          selected && "border-primary ring-2 ring-primary",
        )}
      >
        <span className="flex h-(--strip-h) w-full items-center justify-center overflow-hidden bg-muted">
          <CrossfadeImage
            src={thumb}
            alt=""
            className="object-cover"
            loading="lazy"
            fallback={<span className="line-clamp-3 px-1.5 text-xs leading-tight text-muted-foreground wrap-anywhere">{shot.excerpt}</span>}
          />
        </span>
        <span className="truncate px-1.5 py-0.5 font-mono text-xs font-semibold">{shot.id}</span>
      </button>
      {sortable && (
        <span className="glass-media absolute top-0.5 right-0.5 rounded-md">
          <SortableHandle label={t("shots_reorder", { id: shot.id })} />
        </span>
      )}
    </div>
  );
}
