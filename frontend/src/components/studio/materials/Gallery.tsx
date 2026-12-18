import { useEffect, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Music } from "lucide-react";
import { materialsApi, materialUrl } from "@/api/materials";
import { Button } from "@/components/ui/button";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import { useProjectsStore } from "@/stores/projects-store";
import type { LibraryItem, MediaType } from "@/types/materials";
import { errMsg } from "@/utils/async";

export const control =
  "min-h-9 min-w-0 max-w-full rounded-lg border bg-background px-2 text-sm focus-visible:ring-2 focus-visible:ring-ring";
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
}: {
  project?: string;
  sources?: boolean;
  types?: MediaType[];
  revision?: number;
  toolbar?: ReactNode;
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
  const [data, set] = useState<{ key: string; items: LibraryItem[]; total: number; error?: string; pages: number }>();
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
  return (
    <>
      <div className="flex flex-wrap items-center gap-2 px-3 py-2 text-sm">
        <input
          type="search"
          className={control + " w-40 flex-auto"}
          aria-label={t("mat_search")}
          placeholder={t(sources ? "mat_search" : "mat_search_prompt")}
          value={q}
          onChange={(e) => search(e.target.value)}
        />
        {types.length > 1 && (
          <select
            className={control}
            aria-label={t("mat_type")}
            value={media}
            onChange={(e) => setMedia(e.target.value)}
          >
            <option value="">{t("mat_type")}</option>
            {types.map((type) => (
              <option value={type} key={type}>
                {t("mat_" + type)}
              </option>
            ))}
          </select>
        )}
        <select
          className={control}
          aria-label={t("mat_origin")}
          value={origin}
          onChange={(e) => setOrigin(e.target.value)}
        >
          <option value="">{t("mat_origin")}</option>
          {(sources ? categories : origins).map((k) => (
            <option value={k} key={k}>
              {t("mat_" + k)}
            </option>
          ))}
        </select>
        {!sources && (
          <>
            <select
              className={control}
              aria-label={t("mat_sort")}
              value={sort}
              onChange={(e) => setSort(e.target.value)}
            >
              {["newest", "oldest", "name", "updated"].map((k) => (
                <option value={k} key={k}>
                  {t("mat_" + k)}
                </option>
              ))}
            </select>
            <Button
              variant="outline"
              size="sm"
              aria-pressed={favorite}
              className="aria-pressed:bg-primary aria-pressed:text-primary-foreground"
              onClick={() => setFavorite(!favorite)}
            >
              {t("mat_favorites")}
            </Button>
          </>
        )}
        {toolbar}
      </div>
      <div
        key={key}
        role="region"
        aria-label={t("mat_materials")}
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- 画廊独立滚动，需要键盘聚焦后翻页
        tabIndex={0}
        className="min-h-0 flex-1 overflow-y-auto p-3"
      >
        {!current ? (
          <p role="status">{t("common:loading")}</p>
        ) : current.error ? (
          <p role="alert">
            {current.error} <Button onClick={() => bump(refresh + 1)}>{t("common:retry")}</Button>
          </p>
        ) : (
          !items.length && <p className="py-10 text-center text-muted-foreground">{t("mat_empty")}</p>
        )}
        <div className="columns-[14rem] gap-3">
          {items.map((item) => {
            const src = materialUrl(project, item, 640);
            const aspectRatio =
              "width" in item && item.width && item.height ? item.width + "/" + item.height : undefined;
            return (
              <article
                key={item.relative_path}
                className="mb-3 inline-block w-full break-inside-avoid overflow-hidden rounded-2xl border bg-card align-top text-sm shadow-xs"
              >
                {children(
                  item,
                  items,
                  <>
                    {item.media_type === "image" ? (
                      <img loading="lazy" className="w-full object-contain" style={{ aspectRatio }} src={src} alt="" />
                    ) : item.media_type === "video" ? (
                      <video
                        className="w-full"
                        style={{ aspectRatio }}
                        src={src}
                        muted
                        playsInline
                        preload="metadata"
                      />
                    ) : (
                      <span className="grid h-24 place-items-center bg-muted">
                        <Music className="size-8" />
                      </span>
                    )}
                    <span className="block truncate px-3 pt-2 text-left font-medium">{item.name}</span>
                    <span className="block truncate px-3 pb-2 text-left text-xs text-muted-foreground">
                      {"id" in item
                        ? t("mat_" + item.source_kind)
                        : [
                            t("mat_" + item.source_category),
                            item.version && "v" + item.version,
                            item.current && t("shots_viewer_current"),
                          ]
                            .filter(Boolean)
                            .join(" · ")}
                    </span>
                  </>,
                )}
              </article>
            );
          })}
        </div>
        {current && current.items.length < current.total && (
          <Button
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
