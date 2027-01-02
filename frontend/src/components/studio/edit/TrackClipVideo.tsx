import { memo, useMemo, type CSSProperties } from "react";
import { useTranslation } from "react-i18next";
import { Blend, ImageOff, Plus } from "lucide-react";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent } from "@/components/ui/popover";
import { useProjectsStore } from "@/stores/projects-store";
import { EDIT_TRANSITIONS, type EditClip } from "@/types/edit-timeline";
import { useEpisodeScript } from "../shots/episode-shots";
import { useEditSession } from "./edit-session";
import { formatSeconds } from "./timeline-format";

export function useThumbnails() {
  const { shots } = useEpisodeScript();
  const { project } = useEditSession();
  const fingerprints = useProjectsStore((s) => s.assetFingerprints);
  return useMemo(() => new Map(shots.map(({ id, thumbnail, row }) => {
    const path = (row.generated_assets as { video_thumbnail?: string } | undefined)?.video_thumbnail || thumbnail;
    return [id, path ? API.getFileUrl(project, path, fingerprints[path] ?? null, { width: 160 }) : null];
  })), [shots, project, fingerprints]);
}

// The upper rail belongs exclusively to transitions. No hit testing depends on z-index.
const CUT_HEIGHT = 18;
export const TRIM_TOP = CUT_HEIGHT + 2;

export const CutTransition = memo(function CutTransition({
  clipId,
  transitionType,
  left,
  width,
  disabled,
  adjacent,
  open,
  onToggle,
}: {
  clipId: string;
  transitionType: string | null;
  left: number;
  width: number;
  disabled: boolean;
  adjacent: boolean;
  open: boolean;
  onToggle: (clipId: string, anchor: HTMLButtonElement) => void;
}) {
  const { t } = useTranslation("dashboard");
  const label = transitionType
    ? t(`edit_transition_${transitionType}`, { defaultValue: transitionType })
    : t("edit_view_transition_none");
  const title = t("edit_view_field_transition") + " · " + label;
  return (
    <button
      type="button"
      disabled={disabled}
      title={title}
      aria-label={title}
      aria-haspopup="dialog"
      aria-expanded={open}
      data-cut-clip-id={clipId}
      className="edit-cut tr focus-ring absolute top-0 grid -translate-x-1/2 cursor-pointer place-items-center overflow-hidden rounded-md border bg-card text-muted-foreground shadow-xs hover:text-primary disabled:cursor-not-allowed data-[active=true]:bg-primary data-[active=true]:text-primary-foreground"
      data-active={!!transitionType}
      data-reveal={!!transitionType || adjacent || open}
      style={{ left: `${left}px`, height: `${CUT_HEIGHT}px`, width: `${width}px` }}
      onClick={(event) => onToggle(clipId, event.currentTarget)}
    >
      {transitionType ? <Blend className="size-3.5" /> : <Plus className="size-3" />}
    </button>
  );
});

export const CutTransitionPopover = memo(function CutTransitionPopover({
  clip,
  anchor,
  disabled,
  onClose,
  onCommitTransition,
}: {
  clip: EditClip;
  anchor: HTMLButtonElement;
  disabled: boolean;
  onClose: () => void;
  onCommitTransition: (clip: EditClip, type: (typeof EDIT_TRANSITIONS)[number] | null) => void;
}) {
  const { t } = useTranslation("dashboard");
  const current = clip.transition_to_next;
  const label = (type: string | undefined) =>
    type ? t(`edit_transition_${type}`, { defaultValue: type }) : t("edit_view_transition_none");
  return (
    <Popover
      open
      onOpenChange={(nextOpen, details) => {
        if (nextOpen) return;
        if (details?.reason === "outside-press") {
          const target = details.event instanceof Event ? details.event.target : null;
          const cutButton = target instanceof Element ? target.closest<HTMLButtonElement>(".edit-cut") : null;
          if (cutButton && !cutButton.disabled) return;
        }
        onClose();
        if (details?.reason === "escape-key" && anchor.isConnected) {
          anchor.focus({ preventScroll: true });
        }
      }}
    >
      <PopoverContent
        anchor={anchor}
        side="top"
        finalFocus={() => (anchor.isConnected ? anchor : false)}
        className="glass-surface w-auto gap-1 p-1.5"
      >
        {[null, ...EDIT_TRANSITIONS].map((type) => (
          <Button
            key={type ?? "none"}
            variant="ghost"
            size="sm"
            aria-pressed={(current?.type ?? null) === type}
            className="justify-start aria-pressed:bg-muted"
            disabled={disabled}
            onClick={() => {
              onClose();
              if ((current?.type ?? null) === type) return;
              onCommitTransition(clip, type);
            }}
          >
            {label(type ?? undefined)}
          </Button>
        ))}
      </PopoverContent>
    </Popover>
  );
});

export const TrackClipVideo = memo(function TrackClipVideo({ clip, thumbnail, image }: {
  clip: EditClip; thumbnail?: string | null; image: boolean;
}) {
  const { t } = useTranslation("dashboard");
  const kind = image ? "image" : clip.status === "ready" || clip.status === "video_short" ? "video" : "placeholder";
  return <span className="edit-strip @container pointer-events-none absolute inset-0 flex flex-col justify-between p-1" data-kind={kind}
    style={thumbnail ? { "--tile": `url(${JSON.stringify(thumbnail)})` } as CSSProperties : undefined}>
    <span className="flex min-w-0 items-center gap-1">
      {!thumbnail && <ImageOff aria-hidden className="size-3 shrink-0" />}
      {clip.source_kind === "material" && <span className="rounded bg-black/60 px-1">{t("edit_material")}</span>}
      <b className="truncate">{clip.name ?? clip.unit_id ?? clip.material_id}</b>
    </span>
    <span className="flex min-w-0 items-center gap-1">
      <span data-edit-kind={kind} className="size-2.5 shrink-0 overflow-hidden rounded-full text-transparent @min-[72px]:size-auto @min-[72px]:truncate @min-[72px]:rounded @min-[72px]:px-1 @min-[72px]:text-xs">
        {clip.status !== "ready" && !image ? t(`edit_clip_status_${clip.status}`) : t(`edit_kind_${kind}`)}
      </span>
      <span className="edit-duration ml-auto shrink-0 tabular-nums">{formatSeconds(clip.duration)}s</span>
    </span>
  </span>;
});
