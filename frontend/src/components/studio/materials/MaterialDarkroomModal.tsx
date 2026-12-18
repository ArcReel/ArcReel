import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { materialsApi, materialUrl } from "@/api/materials";
import type { LibraryItem, MaterialRecord } from "@/types/materials";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { bounded, Slider, Zoomable, zoomAtPoint } from "../shots/ShotViewer";
import { control } from "./Gallery";

export function MaterialDarkroomModal({
  project,
  item,
  items,
  close,
  reuse,
  error,
}: {
  error: string;
  project?: string;
  item: LibraryItem;
  items: LibraryItem[];
  close: () => void;
  reuse: (item: MaterialRecord) => Promise<boolean>;
}) {
  const { t } = useTranslation("dashboard");
  const [zoom, setZoom] = useState({ scale: 1, x: 0, y: 0 });
  const [attempted, attempt] = useState(false);
  const [compare, pick] = useState("");
  const [wipe, slide] = useState(false);
  const src = materialUrl(project, item);
  const params = "id" in item ? item.generation_params : null;
  const group = params?.candidate_group_id;
  const [siblings, update] = useState<MaterialRecord[]>([]);
  const prompt = "prompt" in item ? item.prompt : null;
  const count = params?.count ?? 1;
  // A filter or a page boundary may hide siblings. Match the group, never just the prompt.
  useEffect(() => {
    if (
      !group ||
      !prompt ||
      count <= items.filter((i) => "id" in i && i.generation_params?.candidate_group_id === group).length
    )
      return;
    const controller = new AbortController();
    const { signal } = controller;
    async function load() {
      const matches: MaterialRecord[] = [];
      let offset = 0;
      while (!signal.aborted) {
        const query = new URLSearchParams({
          q: prompt!.slice(0, 80),
          media_type: item.media_type,
          offset: String(offset),
          limit: "200",
        });
        const page = await materialsApi.list(project, query, signal);
        matches.push(...page.items.filter((i) => i.generation_params?.candidate_group_id === group));
        offset += page.items.length;
        if (!page.items.length || offset >= page.total || matches.length >= count) break;
      }
      if (!signal.aborted) update(matches);
    }
    void load().catch((e: unknown) => {
      if (!signal.aborted) console.warn("material candidates", e);
    });
    return () => controller.abort();
  }, [group, count, item.media_type, items, project, prompt]);
  const candidates = [...new Map([...items, ...siblings].map((i) => [i.relative_path, i])).values()];
  const others = group
    ? candidates.filter(
        (i): i is MaterialRecord =>
          "id" in i && i.relative_path !== item.relative_path && i.generation_params?.candidate_group_id === group,
      )
    : [];
  const other = others.find((i) => i.id === compare);
  const second = other && materialUrl(project, other);
  const pane = (url: string) => (
    <div className="flex min-h-0 min-w-0 flex-1 items-center justify-center overflow-hidden rounded-xl bg-black">
      {item.media_type === "image" ? (
        <Zoomable src={url} view={zoom} onView={setZoom} />
      ) : item.media_type === "video" ? (
        // eslint-disable-next-line jsx-a11y/media-has-caption -- 原始素材没有附带的字幕轨
        <video className="size-full object-contain" controls src={url} />
      ) : (
        // eslint-disable-next-line jsx-a11y/media-has-caption -- 原始音频没有附带的字幕轨
        <audio controls src={url} />
      )}
    </div>
  );
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) close();
      }}
    >
      <DialogContent
        size="viewer"
        onKeyDown={(e) => {
          if (
            item.media_type !== "image" ||
            !(e.target instanceof HTMLElement) ||
            e.target.closest("select,[role=slider]")
          )
            return;
          const delta = (
            { ArrowLeft: [40, 0], ArrowRight: [-40, 0], ArrowUp: [0, 40], ArrowDown: [0, -40] } as Record<
              string,
              number[]
            >
          )[e.key];
          if (delta && zoom.scale > 1) {
            e.preventDefault();
            const pane = e.currentTarget.querySelector<HTMLElement>("[data-pan]");
            setZoom(bounded({ ...zoom, x: zoom.x + delta[0], y: zoom.y + delta[1] }, pane));
          }
        }}
        className="shot-darkroom surface-media gap-3 rounded-none p-4 text-white"
      >
        <DialogTitle className="truncate pr-10">{item.name}</DialogTitle>
        <div className="flex min-h-0 flex-1 flex-col gap-3 md:flex-row">
          {second && wipe && item.media_type === "image" ? (
            <Slider a={src} b={second} labelA="A" labelB="B" view={zoom} onView={setZoom} />
          ) : (
            <>
              {pane(src)}
              {second && pane(second)}
            </>
          )}
          <aside className="glass-surface max-h-[32vh] space-y-3 overflow-y-auto rounded-xl p-4 text-foreground md:max-h-full md:w-72">
            {"id" in item ? (
              <>
                <p className="text-xs text-muted-foreground">
                  {[
                    item.width && item.height && item.width + " × " + item.height,
                    item.duration_seconds && item.duration_seconds + "s",
                    item.extension,
                    new Date(item.created_at).toLocaleString(),
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </p>
                <p className="whitespace-pre-wrap wrap-anywhere">{item.prompt}</p>
                <p className="wrap-anywhere">
                  {[params?.model, params?.aspect_ratio, params?.resolution].filter(Boolean).join(" · ")}
                </p>
                {params?.model && item.prompt && (
                  <Button
                    onClick={() => {
                      attempt(true);
                      void reuse(item).then((ok) => {
                        if (ok) close();
                      });
                    }}
                  >
                    {t("mat_reuse")}
                  </Button>
                )}
              </>
            ) : (
              <p>
                {t("mat_" + item.source_category)} · {item.resource_id} {item.version && "v" + item.version}
              </p>
            )}
            {attempted && error && (
              <p role="alert" className="text-destructive">
                {error}
              </p>
            )}
            {others.length > 0 && (
              <select
                className={control}
                aria-label={t("shots_viewer_compare")}
                value={compare}
                onChange={(e) => pick(e.target.value)}
              >
                <option value="">{t("shots_viewer_compare_off")}</option>
                {others.map((i) => (
                  <option key={i.id} value={i.id}>
                    B · #{i.generation_params?.candidate_index} {i.name}
                  </option>
                ))}
              </select>
            )}
            {second && item.media_type === "image" && (
              <Button variant="outline" onClick={() => slide(!wipe)}>
                {t(wipe ? "shots_viewer_compare_side" : "shots_viewer_compare_slide")}
              </Button>
            )}
          </aside>
        </div>
        {item.media_type === "image" && (
          <div className="glass-media flex items-center gap-2 self-center rounded-full px-3">
            <Button
              variant="ghost"
              aria-label={t("shots_viewer_zoom_out")}
              onClick={() => setZoom(zoomAtPoint(zoom, zoom.scale / 1.25, 0, 0))}
            >
              −
            </Button>
            <Button variant="ghost" onClick={() => setZoom({ scale: 1, x: 0, y: 0 })}>
              {Math.round(zoom.scale * 100)}%
            </Button>
            <Button
              variant="ghost"
              aria-label={t("shots_viewer_zoom_in")}
              onClick={() => setZoom(zoomAtPoint(zoom, zoom.scale * 1.25, 0, 0))}
            >
              +
            </Button>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
