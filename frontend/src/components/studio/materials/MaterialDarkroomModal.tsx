import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { materialsApi, materialUrl } from "@/api/materials";
import type { LibraryItem, MaterialRecord } from "@/types/materials";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { bounded, Slider, Zoomable, zoomAtPoint } from "../shots/ShotViewer";
import { Columns2, Minus, Plus, RotateCcw, X } from "lucide-react";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { mediaModelLabel, useMediaModelConfig } from "../shared/useMediaModelConfig";
import { StudioSelect } from "../shared/StudioSelect";
import { MediaScoreBadge } from "../shared/MediaScoreBadge";
import { useVersions } from "../shared/versions";
import { durationLabel } from "./Gallery";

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
  const [open, setOpen] = useState(true);
  const config = useMediaModelConfig("materials");
  const [zoom, setZoom] = useState({ scale: 1, x: 0, y: 0 });
  const [attempted, attempt] = useState(false);
  const [compare, pick] = useState("");
  const [wipe, slide] = useState(false);
  const src = materialUrl(project, item);
  const preview = materialUrl(project, item, 640);
  const params = "id" in item ? item.generation_params : null;
  const source = "resource_type" in item ? item : null;
  const history = useVersions(project ?? "", source?.resource_type ?? "", source?.resource_id ?? null, !!project && !!source?.version);
  const version = history.list?.find(v => v.version === source?.version);
  const evaluation = params?.evaluation ?? version?.evaluation;
  const group = params?.candidate_group_id;
  const [siblings, update] = useState<MaterialRecord[]>([]);
  const [refresh, bump] = useState(0);
  const prompt = "prompt" in item ? item.prompt : null;
  const count = params?.count ?? 1;
  useEffect(() => {
    if (!group) return;
    const eventName = project ? "project-materials-change" : "global-materials-change";
    const onChange = (event: Event) => {
      const detail = (event as CustomEvent<string | undefined>).detail;
      if (!project || !detail || detail === project) bump((n) => n + 1);
    };
    window.addEventListener(eventName, onChange);
    return () => window.removeEventListener(eventName, onChange);
  }, [group, project]);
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
  }, [group, count, item.media_type, items, project, prompt, refresh]);
  const candidates = [...new Map([...items, ...siblings].map((i) => [i.relative_path, i])).values()];
  const others = group
    ? candidates.filter(
        (i): i is MaterialRecord =>
          "id" in i && i.relative_path !== item.relative_path && i.generation_params?.candidate_group_id === group,
      )
    : [];
  const compareLabel = t("mat_compare_candidates", { n: others.length });
  const other = others.find((i) => i.id === compare);
  const second = other && materialUrl(project, other);
  const previewB = other && materialUrl(project, other, 640);
  const labelA = <>A <MediaScoreBadge evaluation={evaluation} pending={version?.evaluation_state === "pending"} /></>;
  const labelB = <>B <MediaScoreBadge evaluation={other?.generation_params?.evaluation} /></>;
  const pane = (url: string, previewSrc?: string) => (
    <div className="surface-media relative flex min-h-0 min-w-0 flex-1 items-center justify-center overflow-hidden rounded-xl">
      {second && (
        <span className="glass-media pointer-events-none absolute top-3 left-3 z-10 rounded-lg px-2 py-1 text-xs">
          {url === src ? labelA : labelB}
        </span>
      )}
      {item.media_type === "image" ? (
        <Zoomable src={url} previewSrc={previewSrc} view={zoom} onView={setZoom} />
      ) : item.media_type === "video" ? (
        // eslint-disable-next-line jsx-a11y/media-has-caption -- 原始素材没有附带的字幕轨
        <video className="size-full object-contain" controls src={url} />
      ) : (
        // eslint-disable-next-line jsx-a11y/media-has-caption -- 原始音频没有附带的字幕轨
        <audio className="max-md:max-w-full" controls src={url} />
      )}
    </div>
  );
  return (
    <Dialog
      open={open}
      onOpenChange={setOpen}
      onOpenChangeComplete={(visible) => {
        if (!visible) close();
      }}
    >
      <DialogContent
        size="viewer"
        showCloseButton={false}
        onKeyDown={(e) => {
          if (
            item.media_type !== "image" ||
            !(e.target instanceof HTMLElement) ||
            e.defaultPrevented ||
            e.target.closest("[role=combobox],[role=listbox],[role=slider],.sg-seg")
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
        className="mat-darkroom shot-darkroom w-screen max-w-none gap-3 rounded-none p-3 text-white md:p-4"
      >
        <header className="flex flex-wrap items-center gap-2">
          <DialogTitle className="mr-auto min-w-0 flex-1 basis-24 truncate px-2 max-md:basis-[calc(100%-3.5rem)]">{item.name}</DialogTitle>
          {others.length > 0 && (
            <StudioSelect
              label={compareLabel}
              icon={<Columns2 aria-hidden />}
              value={compare}
              onChange={pick}
              className="glass-media md:max-w-[40vw] max-md:order-last max-md:w-full"
              options={[
                { value: "", label: second ? t("shots_viewer_compare_off") : compareLabel },
                ...others.map((i) => {
                  const index = i.generation_params?.candidate_index;
                  return {
                    value: i.id,
                    label: index == null ? i.name : t("mat_candidate", { n: index + 1 }) + " · " + i.name,
                  };
                }),
              ]}
            />
          )}
          {second && item.media_type === "image" && (
            <SegmentedControl
              className="shot-seg glass-media max-md:order-last max-md:mx-auto"
              label={t("shots_viewer_compare")}
              value={wipe ? "slide" : "side"}
              onChange={(v) => slide(v === "slide")}
              options={[
                { value: "side", label: t("shots_viewer_compare_side") },
                { value: "slide", label: t("shots_viewer_compare_slide") },
              ]}
            />
          )}
          <Button
            variant="ghost"
            size="icon"
            className="glass-media rounded-full"
            aria-label={t("common:close")}
            onClick={() => setOpen(false)}
          >
            <X />
          </Button>
        </header>
        <div className="flex min-h-0 flex-1 flex-col gap-3 md:flex-row">
          <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-3">
            <div className="flex min-h-0 flex-1 gap-1 overflow-hidden rounded-2xl">
              {second && wipe && item.media_type === "image" ? (
                <Slider a={src} b={second} previewA={preview} previewB={previewB} labelA={labelA} labelB={labelB} view={zoom} onView={setZoom} />
              ) : (
                <>
                  {pane(src, preview)}
                  {second && pane(second, previewB)}
                </>
              )}
            </div>
            {item.media_type === "image" && (
              <div
                role="group"
                aria-label={t("shots_viewer_zoom")}
                className="glass-media flex shrink-0 items-center self-center rounded-full p-1"
              >
                <Button
                  size="icon"
                  className="rounded-full"
                  variant="ghost"
                  aria-label={t("shots_viewer_zoom_out")}
                  onClick={() => setZoom(zoomAtPoint(zoom, zoom.scale / 1.25, 0, 0))}
                >
                  <Minus />
                </Button>
                <Button
                  className="w-16 rounded-full tabular-nums"
                  variant="ghost"
                  onClick={() => setZoom({ scale: 1, x: 0, y: 0 })}
                >
                  {Math.round(zoom.scale * 100)}%
                </Button>
                <Button
                  size="icon"
                  className="rounded-full"
                  variant="ghost"
                  aria-label={t("shots_viewer_zoom_in")}
                  onClick={() => setZoom(zoomAtPoint(zoom, zoom.scale * 1.25, 0, 0))}
                >
                  <Plus />
                </Button>
              </div>
            )}
          </div>
          <aside className="glass-surface flex max-h-[32dvh] shrink-0 flex-col gap-4 overflow-y-auto rounded-2xl p-4 md:max-h-full md:w-72 md:self-start">
            {!second && <MediaScoreBadge evaluation={evaluation} pending={version?.evaluation_state === "pending"} />}
            {"id" in item ? (
              <>
                <div className="flex flex-wrap gap-1.5 text-xs tabular-nums">
                  {[
                    t("mat_" + item.media_type),
                    item.width && item.height && item.width + " × " + item.height,
                    item.duration_seconds != null && durationLabel(item.duration_seconds),
                    item.extension.replace(/^\./, "").toUpperCase(),
                  ]
                    .filter(Boolean)
                    .map((v, i) => (
                      <span key={i} className="rounded-full bg-white/10 px-2.5 py-1 max-md:wrap-anywhere">
                        {v}
                      </span>
                    ))}
                  <time className="basis-full px-1 pt-1 text-white/65" dateTime={item.created_at}>
                    {new Date(item.created_at).toLocaleString()}
                  </time>
                </div>
                {item.prompt && (
                  <blockquote className="rounded-xl bg-black/20 p-3 leading-relaxed whitespace-pre-wrap wrap-anywhere">
                    {item.prompt}
                  </blockquote>
                )}
                {params && (
                  <div className="flex flex-wrap gap-1.5 text-xs">
                    {params.model && (
                      <span className="max-w-full truncate rounded-full bg-white/10 px-2.5 py-1 max-md:wrap-anywhere">
                        {mediaModelLabel(params.model, config?.options)}
                      </span>
                    )}
                    {[params.aspect_ratio, params.resolution, params.generate_audio && t("mat_sound")]
                      .filter(Boolean)
                      .map((v, i) => (
                        <span key={i} className="rounded-xl border border-white/15 px-2 py-1 wrap-anywhere">
                          {v}
                        </span>
                      ))}
                  </div>
                )}
                {params?.model && item.prompt && (
                  <Button
                    className="h-auto min-h-8 w-full rounded-2xl py-1.5 whitespace-normal"
                    onClick={() => {
                      attempt(true);
                      void reuse(item).then((ok) => {
                        if (ok) setOpen(false);
                      });
                    }}
                  >
                    <RotateCcw />
                    {t("mat_reuse")}
                  </Button>
                )}
              </>
            ) : (
              <p className="wrap-anywhere">
                {[t("mat_" + item.source_category), item.version && "v" + item.version, item.current && t("shots_viewer_current")]
                  .filter(Boolean)
                  .join(" · ")}
              </p>
            )}
            {attempted && error && (
              <p role="alert" className="rounded-xl bg-red-400/10 p-2 text-red-200">
                {error}
              </p>
            )}
          </aside>
        </div>
      </DialogContent>
    </Dialog>
  );
}
