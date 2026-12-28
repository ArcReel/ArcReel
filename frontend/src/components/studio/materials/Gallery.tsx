import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import {
  ArrowDownWideNarrow,
  AudioLines,
  Check,
  Film,
  Image,
  ImageOff,
  Images,
  Layers,
  Loader2,
  Music,
  SearchX,
  SlidersHorizontal,
  Star,
  Upload,
} from "lucide-react";
import { cn } from "cn";
import { materialsApi, materialUrl } from "@/api/materials";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Button } from "@/components/ui/button";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import { useAuthStore } from "@/stores/auth-store";
import { galleryCache, invalidateGalleryCache } from "../navigation-cache";
import { useProjectsStore } from "@/stores/projects-store";
import type { TaskItem } from "@/types";
import type { LibraryItem, MediaType } from "@/types/materials";
import { errMsg } from "@/utils/async";

import { SegmentedControl } from "@/components/ui/segmented-control";
import { LibraryHeader } from "../shared/LibraryHeader";
import { StudioSelect } from "../shared/StudioSelect";
import "./materials.css";

const icons = { image: Image, video: Film, audio: Music };

function waveform(seed: string) {
  let state = 2166136261;
  for (const char of seed) state = Math.imul(state ^ char.charCodeAt(0), 16777619);
  const phase = ((state >>> 0) / 2 ** 32) * Math.PI;
  return Array.from({ length: 39 }, (_, i) => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    const envelope = Math.sin((Math.PI * i) / 38) * (0.6 + 0.4 * Math.sin(i * 0.62 + phase));
    return Math.round(5 + envelope * (14 + (34 * state) / 2 ** 32));
  });
}

const skeletonRatios = [16 / 9, 3 / 4, 1, 4 / 3, 9 / 16, 4 / 3, 16 / 9, 1, 3 / 4, 16 / 9, 1, 4 / 3];

type Tile = { ratio: number } & (
  | { item: LibraryItem }
  | { task: TaskItem; prompt: string }
  | { skeleton: number }
);

function generatingTile(task: TaskItem): Tile {
  const spec = task.payload?.spec;
  const params = spec && typeof spec === "object" ? (spec as Record<string, unknown>) : task.payload;
  const prompt = params?.prompt;
  const [w, h] = String(params?.aspect_ratio).split(/[:/]/).map(Number);
  const ratio = w / h;
  return {
    task,
    prompt: typeof prompt === "string" ? prompt : "",
    ratio: Number.isFinite(ratio) && ratio > 0 ? ratio : 16 / 9,
  };
}

// All tiles share a grid row so changing columns never reparents a keyed preview.
// Percentage margins resolve against column width. Audio and gaps use fixed rems.
function masonry(tiles: Tile[], count: number) {
  const columns = Array.from({ length: count }, (_, i) => ({ index: i + 1, height: 0, relative: 0, fixed: 0 }));
  return tiles.map((tile) => {
    const column = columns.reduce((a, b) => (a.height <= b.height ? a : b));
    const style = {
      gridColumn: column.index,
      gridRow: 1,
      marginTop: `calc(${column.relative * 100}% + ${column.fixed}rem)`,
      aspectRatio: tile.ratio || undefined,
    };
    column.height += tile.ratio ? 1 / tile.ratio : 0.68;
    if (tile.ratio) column.relative += 1 / tile.ratio;
    else column.fixed += 11; // h-44 waveform
    column.fixed += 0.875; // gap-3.5
    return { tile, style };
  });
}

function useGalleryColumns() {
  const grid = useRef<HTMLDivElement>(null);
  const [count, setCount] = useState(4);
  useLayoutEffect(() => {
    const node = grid.current;
    if (!node) return;
    function measure(width: number) {
      if (width > 0) setCount(width >= 1280 ? 5 : width >= 980 ? 4 : width >= 680 ? 3 : width >= 420 ? 2 : 1);
    }
    measure(node.clientWidth);
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => measure(entry.contentRect.width));
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  return { grid, count };
}

export function durationLabel(seconds: number) {
  const total = Math.round(seconds);
  return Math.floor(total / 60) + ":" + String(total % 60).padStart(2, "0");
}

const decodedMediaUrls = new Set<string>();

function MediaFrame({ src, video }: { src: string; video: boolean }) {
  const { t } = useTranslation("common");
  const [state, setState] = useState<"loading" | "ready" | "error">(() =>
    decodedMediaUrls.has(src) ? "ready" : "loading",
  );
  const ready = state === "ready";
  function loaded() {
    decodedMediaUrls.add(src);
    if (decodedMediaUrls.size > 500) decodedMediaUrls.delete(decodedMediaUrls.values().next().value!);
    setState("ready");
  }
  const frame = {
    src,
    "data-ready": ready,
    className: "mat-frame absolute inset-0 size-full object-contain",
    onError: () => {
      decodedMediaUrls.delete(src);
      setState("error");
    },
  };
  return (
    <>
      <span aria-hidden className="mat-skeleton-layer absolute inset-0" data-loading={state === "loading"} />
      {state === "error" ? (
        <span role="img" aria-label={t("load_failed")} className="mat-failed absolute inset-0 grid place-items-center text-muted-foreground">
          <ImageOff aria-hidden />
        </span>
      ) : video ? (
        <video {...frame} onLoadedData={loaded} muted playsInline preload="metadata" />
      ) : (
        <img
          {...frame}
          alt=""
          loading="lazy"
          decoding={ready ? "sync" : "async"}
          ref={(node) => {
            if (!ready && node?.complete && node.naturalWidth) loaded();
          }}
          onLoad={loaded}
        />
      )}
    </>
  );
}

function MediaPreview({ project, item }: { project?: string; item: LibraryItem }) {
  const { t } = useTranslation("dashboard");
  const src = materialUrl(project, item, 640);
  const audio = item.media_type === "audio";
  const duration = "duration_seconds" in item ? item.duration_seconds : null;
  const source =
    "id" in item
      ? t("mat_" + item.source_kind)
      : [
          t("mat_" + item.source_category),
          item.version && "v" + item.version,
          item.current && t("shots_viewer_current"),
        ]
          .filter(Boolean)
          .join(" · ");
  return (
    <>
      {!audio ? (
        <MediaFrame key={src} src={src} video={item.media_type === "video"} />
      ) : (
        <span
          aria-hidden
          className="flex h-44 items-center justify-between gap-0.5 bg-linear-to-br from-media-audio/25 via-media-audio/10 to-transparent px-4 pb-3 text-media-audio"
        >
          {waveform(item.id).map((height, i) => (
            <span key={i} className="max-w-1 flex-1 rounded-full bg-current" style={{ height }} />
          ))}
        </span>
      )}
      <span
        className={
          audio
            ? "mat-caption"
            : "mat-caption mat-reveal bg-linear-to-t from-black/82 via-black/38 to-transparent text-white"
        }
      >
        <span className="block truncate font-medium">{item.name}</span>
        <span className="block truncate text-xs opacity-80">{source}</span>
      </span>
      {item.media_type !== "image" && (
        <span className="glass-media absolute top-2 left-2 inline-flex items-center gap-1.5 rounded-full px-2 py-1 text-xs tabular-nums">
          {audio ? <AudioLines aria-hidden className="size-3.5" /> : <Film aria-hidden className="size-3.5" />}
          {duration != null ? durationLabel(duration) : t("mat_" + item.media_type)}
        </span>
      )}
      <span
        aria-hidden
        className="mat-check absolute top-2 right-2 hidden size-6 place-items-center rounded-full border border-white/90 bg-black/30 text-white shadow-sm"
      >
        <Check className="size-4" strokeWidth={3} />
      </span>
      {"id" in item && item.favorite && (
        <span className="mat-star glass-media absolute top-2 right-2 rounded-full p-1.5">
          <Star aria-hidden className="size-3.5 fill-amber-300 text-amber-300" />
        </span>
      )}
    </>
  );
}

const origins = [
  "generated",
  "upload",
  "import",
  "saved_from_target",
  "adopted_from_global",
  "promoted_from_project",
  "legacy_bgm",
];
const categories = ["asset_sheet", "storyboard", "end_frame", "shot_video", "grid"];

export function Gallery({
  project,
  sources,
  tasks,
  types = ["image", "video", "audio"],
  revision,
  children,
  toolbar,
  selection,
  leading,
  onUpload,
  picker,
}: {
  project?: string;
  sources?: boolean;
  tasks?: TaskItem[];
  types?: MediaType[];
  revision?: number;
  toolbar?: ReactNode;
  selection?: ReactNode;
  leading?: ReactNode;
  onUpload?: () => void;
  picker?: boolean;
  children: (item: LibraryItem, items: LibraryItem[], preview: ReactNode) => ReactNode;
}) {
  const { t } = useTranslation("dashboard");
  const [q, search] = useState("");
  const [media, setMedia] = useState(types.length === 1 ? types[0] : "");
  const [origin, setOrigin] = useState("");
  const [favorite, setFavorite] = useState(false);
  const [sort, setSort] = useState("newest");
  const [refresh, bump] = useState(0);
  const snapshot = useProjectsStore((s) => (project ? s.projectSnapshotRevisions[project] : null));
  const params = new URLSearchParams();
  const term = useDebouncedValue(q.trim());
  if (term) params.set("q", term);
  if (media) params.set("media_type", media);
  if (origin) params.set(sources ? "source_category" : "source_kind", origin);
  if (!sources) {
    if (favorite) params.set("favorite", "true");
    params.set("sort", sort);
  }
  const query = params.toString();
  const scope = `${useAuthStore.getState().sessionVersion}\0${project ?? ""}\0${JSON.stringify([Boolean(sources), Boolean(picker)])}`;
  const key = `${scope}\0${query}`;
  const [paging, more] = useState({ key, pages: 1 });
  function cachedGallery() {
    const cached = galleryCache.get(key);
    return cached && { ...cached, key, scope, request: "" };
  }
  const region = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (region.current) region.current.scrollTop = 0;
  }, [key]);
  const request = JSON.stringify([key, paging.pages, refresh, revision, snapshot]);
  const [data, set] = useState<{
    key: string;
    scope: string;
    request: string;
    added?: Set<string>;
    items: LibraryItem[];
    total: number;
    error?: string;
    pages: number;
  } | undefined>(cachedGallery);
  if (paging.key !== key) {
    more({ key, pages: 1 });
    // 同一画廊筛选时保留原卡片，切换项目或来源时只复用目标画廊。
    if (data?.scope !== scope) set(cachedGallery());
  }
  useEffect(() => {
    const eventName = project ? "project-materials-change" : "global-materials-change";
    const reload = (event: Event) => {
      if (!project || (event instanceof CustomEvent && event.detail === project)) {
        invalidateGalleryCache(useAuthStore.getState().sessionVersion, project);
        bump((n) => n + 1);
      }
    };
    window.addEventListener(eventName, reload);
    return () => window.removeEventListener(eventName, reload);
  }, [project]);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    async function load() {
      const seen = new Set<string>();
      const items: LibraryItem[] = [];
      let total = 0;
      let offset = 0;
      for (let page = 0; page < paging.pages; page++) {
        const filters = new URLSearchParams(query);
        filters.set("offset", String(offset));
        const result =
          sources && project
            ? await materialsApi.sources(project, filters, signal)
            : await materialsApi.list(project, filters, signal);
        if (signal.aborted) return;
        total = result.total;
        offset += result.items.length;
        for (const item of result.items) {
          if (!seen.has(item.relative_path)) {
            seen.add(item.relative_path);
            items.push(item);
          }
        }
        if (offset >= total || !result.items.length) break;
      }
      galleryCache.set(key, { items, total, pages: paging.pages });
      set((previous) => {
        const known = previous?.key === key ? new Set(previous.items.map((i) => i.relative_path)) : null;
        const added = known && paging.pages === previous?.pages
          ? new Set(items.map((i) => i.relative_path).filter((path) => !known.has(path)))
          : undefined;
        return { key, scope, request, items, total, pages: paging.pages, added };
      });
    }
    void load().catch((error: unknown) => {
      if (!signal.aborted) {
        set((previous) =>
          previous?.key === key && previous.items.length > 0
            ? { ...previous, request, error: errMsg(error) }
            : { key, scope, request, error: errMsg(error), items: [], total: 0, pages: 0 },
        );
      }
    });
    return () => controller.abort();
  }, [query, key, scope, request, paging.pages, project, sources]);
  const current = data?.scope === scope ? data : undefined;
  const fetching = current?.request !== request;
  const items = current?.items.filter((i) => types.includes(i.media_type)) ?? [];
  const { grid, count } = useGalleryColumns();
  const columnCount = picker ? Math.min(count, 3) : count;

  // The task snapshot and material list arrive independently after the same SSE event.
  const [lastTasks, remember] = useState(tasks);
  if (!fetching && lastTasks !== tasks) remember(tasks);
  const pending = new Map((tasks ?? []).map((task) => [task.task_id, task]));
  if (fetching && current?.key === key) {
    for (const task of lastTasks ?? []) if (!pending.has(task.task_id)) pending.set(task.task_id, task);
  }
  const tiles: Tile[] = [];
  for (const task of pending.values()) {
    if (media && task.task_type !== "free_" + media) continue;
    if (
      task.candidate_group_id &&
      items.some((i) =>
        "id" in i &&
        i.generation_params?.candidate_group_id === task.candidate_group_id &&
        i.generation_params?.candidate_index === task.candidate_index,
      )
    ) continue;
    tiles.push(generatingTile(task));
  }
  if (!current) skeletonRatios.forEach((ratio, skeleton) => tiles.push({ ratio, skeleton }));
  for (const item of items) {
    const ratio = "width" in item && item.width && item.height ? item.width / item.height : 1;
    tiles.push({ item, ratio: item.media_type === "audio" ? 0 : ratio });
  }
  const filterCount = Number(!!origin) + Number(favorite) + Number(sort !== "newest");
  const filtered = term || (types.length > 1 && media) || origin || favorite;
  const showClear = !picker && !selection && (filtered || filterCount > 0);
  function clear() {
    search("");
    setMedia(types.length === 1 ? types[0] : "");
    setOrigin("");
    setFavorite(false);
    setSort("newest");
  }
  return (
    <>
      <LibraryHeader
        compact={picker}
        leading={leading}
        label={t("mat_search")}
        placeholder={t(sources ? "mat_search" : "mat_search_prompt")}
        query={q}
        search={search}
        actions={
          <>
            <Popover>
              <PopoverTrigger render={<Button variant="outline" className="rounded-full" />}>
                <SlidersHorizontal />
                {t("mat_filter_sort")}
                {filterCount > 0 && (
                  <span className="grid size-4 place-items-center rounded-full bg-primary text-[10px] text-primary-foreground tabular-nums">
                    {filterCount}
                  </span>
                )}
              </PopoverTrigger>
              <PopoverContent
                align="end"
                aria-label={t("mat_filter_sort")}
                className="glass-surface w-60 rounded-2xl p-3"
              >
                <StudioSelect
                  className="w-full"
                  label={t("mat_origin")}
                  icon={<Layers aria-hidden />}
                  value={origin}
                  onChange={setOrigin}
                  options={["", ...(sources ? categories : origins)].map((value) => ({
                    value,
                    label: t("mat_" + (value || "origin")),
                  }))}
                />
                {!sources && (
                  <>
                    <StudioSelect
                      className="w-full"
                      label={t("mat_sort")}
                      icon={<ArrowDownWideNarrow aria-hidden />}
                      value={sort}
                      onChange={setSort}
                      options={["newest", "oldest", "name", "updated"].map((value) => ({
                        value,
                        label: t("mat_" + value),
                      }))}
                    />
                    <Button
                      variant="ghost"
                      aria-pressed={favorite}
                      className="justify-start rounded-full bg-muted/70 text-xs aria-pressed:bg-amber-400/20 aria-pressed:text-amber-700 dark:aria-pressed:text-amber-300"
                      onClick={() => setFavorite(!favorite)}
                    >
                      <Star className={favorite ? "fill-current" : ""} />
                      {t("mat_favorites")}
                    </Button>
                  </>
                )}
              </PopoverContent>
            </Popover>
            {toolbar}
          </>
        }
      >
        {types.length > 1 && (
          <SegmentedControl
            className="max-w-full overflow-x-auto"
            label={t("mat_type")}
            value={media}
            onChange={setMedia}
            options={[
              { value: "", label: t("mat_all") },
              ...types.map((value) => {
                const Icon = icons[value];
                return { value, label: t("mat_" + value), badge: <Icon aria-hidden className="size-3.5" /> };
              }),
            ]}
          />
        )}
        {selection}
        {showClear && (
          <Button variant="ghost" size="sm" className="ml-auto rounded-full text-muted-foreground" onClick={clear}>
            {t("mat_clear_filters")}
          </Button>
        )}
      </LibraryHeader>
      <div
        ref={region}
        aria-busy={fetching}
        role="region"
        aria-label={t("mat_materials")}
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- 画廊独立滚动，需要键盘聚焦后翻页
        tabIndex={0}
        className={cn("mat-gallery min-h-0 flex-1 overflow-y-auto px-5 pt-2 max-md:px-3", picker ? "pb-6" : "md:px-7")}
      >
        {current?.error ? (
          <p role="alert">
            {current.error} <Button onClick={() => bump(refresh + 1)}>{t("common:retry")}</Button>
          </p>
        ) : (
          !tiles.length &&
          current?.total === 0 && (
            <div className="flex min-h-full flex-col items-center justify-center gap-3 text-center text-sm text-muted-foreground">
              <span className="grid size-14 place-items-center rounded-full bg-muted text-primary">
                {filtered ? <SearchX aria-hidden /> : <Images aria-hidden />}
              </span>
              <p>
                {t(
                  filtered
                    ? "mat_empty"
                    : sources
                      ? "mat_empty_sources"
                      : picker
                        ? "mat_empty"
                        : "mat_empty_library",
                )}
              </p>
              {filtered && !showClear && (
                <Button className="rounded-full" variant="outline" onClick={clear}>
                  {t("mat_clear_filters")}
                </Button>
              )}
              {!filtered && onUpload && (
                <Button className="rounded-full" variant="outline" onClick={onUpload}>
                  <Upload />
                  {t("mat_upload_files")}
                </Button>
              )}
            </div>
          )
        )}
        <div
          ref={grid}
          role={!current ? "status" : undefined}
          aria-label={!current ? t("common:loading") : undefined}
          aria-busy={!current || undefined}
          data-refreshing={!!current?.request && fetching}
          className="mat-grid grid items-start gap-x-3.5"
          style={{ gridTemplateColumns: `repeat(${columnCount}, minmax(0, 1fr))` }}
        >
          {masonry(tiles, columnCount).map(({ tile, style }) => {
            if ("skeleton" in tile) {
              return (
                <div
                  key={"skeleton:" + tile.skeleton}
                  aria-hidden
                  style={style}
                  className="mat-skeleton-layer sg-skeleton-delayed relative w-full rounded-2xl bg-foreground/[0.06] dark:bg-white/[0.05]"
                />
              );
            }
            if ("task" in tile) {
              const running = tile.task.status === "running";
              return (
                <article key={"task:" + tile.task.task_id} style={style}
                  className="mat-generating-tile relative w-full overflow-hidden rounded-2xl bg-(--sg-brand-soft) ring-1 ring-(--sg-brand-line)">
                  <span className="glass-media absolute top-2 left-2 inline-flex items-center gap-1.5 rounded-full px-2 py-1 text-xs">
                    {running && <Loader2 aria-hidden className="mat-spinner size-3.5" />}
                    <span aria-hidden className="mat-dot size-1.5 rounded-full bg-current" />
                    {t(running ? "shots_generating" : "shots_queued")}
                  </span>
                  <p className="absolute inset-x-3 bottom-2 line-clamp-2 text-xs wrap-anywhere text-muted-foreground">{tile.prompt}</p>
                </article>
              );
            }
            const { item } = tile;
            return (
              <article
                key={item.relative_path}
                style={style}
                data-new={current?.added?.has(item.relative_path) || undefined}
                data-audio={item.media_type === "audio" || undefined}
                className="mat-tile relative w-full overflow-hidden rounded-2xl bg-muted/75 text-sm dark:bg-white/[0.05]"
              >
                {children(item, items, <MediaPreview project={project} item={item} />)}
              </article>
            );
          })}
        </div>
        {current && current.items.length < current.total && (
          <Button
            className="mx-auto mt-3.5 flex rounded-full"
            variant="outline"
            disabled={fetching}
            onClick={() => more({ key, pages: paging.pages + 1 })}
          >
            {t("mat_more")}
          </Button>
        )}
      </div>
    </>
  );
}
