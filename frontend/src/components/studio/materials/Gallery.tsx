import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import {
  ArrowDownWideNarrow,
  AudioLines,
  Check,
  Film,
  Image,
  Images,
  Layers,
  Music,
  Search,
  SearchX,
  SlidersHorizontal,
  Star,
  Upload,
  X,
} from "lucide-react";
import { materialsApi, materialUrl } from "@/api/materials";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Button } from "@/components/ui/button";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import { useProjectsStore } from "@/stores/projects-store";
import type { LibraryItem, MediaType } from "@/types/materials";
import { errMsg } from "@/utils/async";

import { SegmentedControl } from "@/components/ui/segmented-control";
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

function masonry(items: LibraryItem[], count: number) {
  const columns = Array.from({ length: count }, () => ({ height: 0, items: [] as LibraryItem[] }));
  for (const item of items) {
    const shortest = columns.reduce((a, b) => (a.height <= b.height ? a : b));
    shortest.items.push(item);
    shortest.height +=
      item.media_type === "audio"
        ? 0.68
        : "width" in item && item.width && item.height
          ? item.height / item.width
          : 1;
  }
  return columns;
}

function useGalleryColumns(key: string) {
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
  }, [key]);
  return { grid, count };
}

export function durationLabel(seconds: number) {
  const total = Math.round(seconds);
  return Math.floor(total / 60) + ":" + String(total % 60).padStart(2, "0");
}

function MediaPreview({ project, item }: { project?: string; item: LibraryItem }) {
  const { t } = useTranslation("dashboard");
  const src = materialUrl(project, item, 640);
  const [loaded, show] = useState<string>();
  const frame = "mat-frame block w-full object-cover " + (loaded === src ? "opacity-100" : "opacity-0");
  const aspectRatio = "width" in item && item.width && item.height ? item.width + "/" + item.height : undefined;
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
      {item.media_type === "image" ? (
        <img
          loading="lazy"
          className={frame}
          ref={(node) => {
            if (loaded !== src && node?.complete && node.naturalWidth) show(src);
          }}
          onLoad={() => show(src)}
          style={{ aspectRatio }}
          src={src}
          alt=""
        />
      ) : item.media_type === "video" ? (
        <video
          className={frame}
          onLoadedData={() => show(src)}
          style={{ aspectRatio }}
          src={src}
          muted
          playsInline
          preload="metadata"
        />
      ) : (
        <span
          aria-hidden
          className="flex h-44 items-center justify-between gap-0.5 bg-linear-to-br from-media-audio/25 via-media-audio/10 to-transparent px-4 pb-3 text-media-audio"
        >
          {waveform("id" in item ? item.id : item.relative_path).map((height, i) => (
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
  types = ["image", "video", "audio"],
  revision,
  children,
  toolbar,
  leading,
  onUpload,
  picker,
}: {
  project?: string;
  sources?: boolean;
  types?: MediaType[];
  revision?: number;
  toolbar?: ReactNode;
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
  const key = JSON.stringify([project, sources, query]);
  const [paging, more] = useState({ key, pages: 1 });
  if (paging.key !== key) more({ key, pages: 1 });
  const [data, set] = useState<{
    key: string;
    items: LibraryItem[];
    total: number;
    error?: string;
    pages: number;
  }>();
  useEffect(() => {
    const eventName = project ? "project-materials-change" : "global-materials-change";
    const reload = (event: Event) => {
      if (!project || (event instanceof CustomEvent && event.detail === project)) bump((n) => n + 1);
    };
    window.addEventListener(eventName, reload);
    return () => window.removeEventListener(eventName, reload);
  }, [project]);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    async function load() {
      const items: LibraryItem[] = [];
      let total = 0;
      for (let page = 0; page < paging.pages; page++) {
        const filters = new URLSearchParams(query);
        filters.set("offset", String(items.length));
        const result =
          sources && project
            ? await materialsApi.sources(project, filters, signal)
            : await materialsApi.list(project, filters, signal);
        if (signal.aborted) return;
        total = result.total;
        items.push(...result.items);
        if (items.length >= total || !result.items.length) break;
      }
      set({ key, items, total, pages: paging.pages });
    }
    void load().catch((error: unknown) => {
      if (!signal.aborted) set({ key, error: errMsg(error), items: [], total: 0, pages: 0 });
    });
    return () => controller.abort();
  }, [query, key, paging.pages, project, sources, refresh, revision, snapshot]);
  const current = data?.key === key ? data : undefined;
  const items = current?.items.filter((i) => types.includes(i.media_type)) ?? [];
  const input = useRef<HTMLInputElement>(null);
  const { grid, count } = useGalleryColumns(key);
  const columns = masonry(items, Math.min(count, picker ? 3 : Math.max(4, items.length)));
  const filterCount = Number(!!origin) + Number(favorite) + Number(sort !== "newest");
  const filtered = term || (types.length > 1 && media) || origin || favorite;
  function clear() {
    search("");
    setMedia(types.length === 1 ? types[0] : "");
    setOrigin("");
    setFavorite(false);
    setSort("newest");
  }
  return (
    <>
      <header className="flex max-h-[35dvh] shrink-0 flex-wrap items-center gap-2 overflow-auto border-b border-border/60 px-4 py-3 md:px-5">
        {leading}
        <div className="flex h-9 min-w-[min(100%,17rem)] max-w-sm flex-1 items-center gap-2 rounded-full bg-muted/70 pr-1.5 pl-3 text-muted-foreground focus-within:ring-2 focus-within:ring-ring/60">
          <Search aria-hidden className="size-4 shrink-0" />
          <input
            ref={input}
            type="search"
            className="min-w-0 flex-1 bg-transparent text-sm text-foreground outline-none placeholder:text-muted-foreground [&::-webkit-search-cancel-button]:hidden"
            aria-label={t("mat_search")}
            placeholder={t(sources ? "mat_search" : "mat_search_prompt")}
            value={q}
            onChange={(e) => search(e.target.value)}
          />
          {q && (
            <Button
              size="icon-xs"
              variant="ghost"
              className="rounded-full"
              aria-label={t("studio_lobby_clear_search")}
              onClick={() => {
                search("");
                input.current?.focus();
              }}
            >
              <X />
            </Button>
          )}
        </div>
        {types.length > 1 && (
          <SegmentedControl
            className="shot-seg"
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
      </header>
      <div
        key={key}
        role="region"
        aria-label={t("mat_materials")}
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- 画廊独立滚动，需要键盘聚焦后翻页
        tabIndex={0}
        className="mat-gallery min-h-0 flex-1 overflow-y-auto p-4 md:p-5"
      >
        {!current ? (
          <p className="grid h-full place-items-center text-sm text-muted-foreground" role="status">
            {t("common:loading")}
          </p>
        ) : current.error ? (
          <p role="alert">
            {current.error} <Button onClick={() => bump(refresh + 1)}>{t("common:retry")}</Button>
          </p>
        ) : (
          !items.length &&
          current.total === 0 && (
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
              {filtered ? (
                <Button className="rounded-full" variant="outline" onClick={clear}>
                  {t("mat_clear_filters")}
                </Button>
              ) : (
                onUpload && (
                  <Button className="rounded-full" variant="outline" onClick={onUpload}>
                    <Upload />
                    {t("mat_upload_files")}
                  </Button>
                )
              )}
            </div>
          )
        )}
        <div ref={grid} className="flex items-start gap-3.5">
          {columns.map((column, index) => (
            <div key={index} className="flex min-w-0 flex-1 flex-col gap-3.5">
              {column.items.map((item) => (
                <article
                  key={item.relative_path}
                  data-audio={item.media_type === "audio" || undefined}
                  className="mat-tile relative w-full overflow-hidden rounded-2xl bg-muted/75 text-sm dark:bg-white/[0.05]"
                >
                  {children(item, items, <MediaPreview project={project} item={item} />)}
                </article>
              ))}
            </div>
          ))}
        </div>
        {current && current.items.length < current.total && (
          <Button
            className="mx-auto mt-3.5 flex rounded-full"
            variant="outline"
            disabled={current.pages !== paging.pages}
            onClick={() => more({ key, pages: paging.pages + 1 })}
          >
            {t("mat_more")}
          </Button>
        )}
      </div>
    </>
  );
}
