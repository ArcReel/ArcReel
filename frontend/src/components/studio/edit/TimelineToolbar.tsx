import { useState, useSyncExternalStore } from "react";
import { ChevronDown, Magnet, Minus, Plus, Redo2, Scissors, Trash2, Undo2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { useEditSession } from "./edit-session";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import type { EditClip } from "@/types/edit-timeline";
import { canSplit } from "./edit-operations";
import { clipLabel } from "./timeline-format";
import type { PreviewPlayer } from "./usePreviewPlayer";

export const ZOOMS = [12, 24, 48, 96, 192];

function GapMenu({ locate }: { locate: (clip: EditClip) => void }) {
  const { t } = useTranslation("dashboard");
  const { view } = useEditSession();
  const [open, setOpen] = useState(false);
  const gaps = view?.readout.clips.filter((clip) => clip.status !== "ready");
  if (!gaps?.length) return null;
  const label = t("edit_gaps", { count: gaps.length });
  return <Popover open={open} onOpenChange={setOpen}>
    <PopoverTrigger title={label} aria-label={label}
      className="glass-surface focus-ring ml-1 flex min-w-0 max-md:ml-0 max-md:min-h-[40px] max-md:min-w-[40px] max-md:px-1 cursor-pointer items-center gap-1 rounded-full px-2 py-1 text-xs font-medium text-warn hover:bg-warn/10">
      <span className="truncate">{label}</span><ChevronDown className="size-3 shrink-0" />
    </PopoverTrigger>
    <PopoverContent side="top" aria-label={label} className="glass-surface max-h-64 gap-0.5 p-1.5">
      {gaps.map((clip, index) => <button type="button" key={clip.id}
        className="focus-ring flex shrink-0 cursor-pointer items-center justify-between gap-2 rounded-md px-2 py-2 text-left text-xs tabular-nums hover:bg-muted"
        onClick={() => { setOpen(false); locate(clip); }}>
        <span>{clipLabel(clip, index)}</span><span className="text-warn">{t(`edit_clip_status_${clip.status}`)}</span>
      </button>)}
    </PopoverContent>
  </Popover>;
}

/** 仅在播放头跨过所选片段可分割边界时才重渲染的分割按钮。 */
function SplitButton({
  player,
  clip,
  editable,
  onSplit,
}: {
  player: PreviewPlayer;
  clip: EditClip | undefined;
  editable: boolean;
  onSplit: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const enabled = useSyncExternalStore(
    player.subscribeTime,
    () => !!(editable && clip && canSplit(clip, player.getTime())),
  );
  const label = t("edit_split") + " (S)";
  return (
    <Button
      size="icon-sm"
      variant="ghost"
      disabled={!enabled}
      title={label}
      aria-label={label}
      onClick={enabled ? onSplit : undefined}
    >
      <Scissors aria-hidden />
    </Button>
  );
}

export function TimelineToolbar({
  zoom,
  setZoom,
  snap,
  toggleSnap,
  player,
  selectedClip,
  editable,
  onSplit,
  remove,
  locate,
}: {
  locate: (clip: EditClip) => void;
  zoom: number;
  setZoom: (zoom: number) => void;
  snap: boolean;
  toggleSnap: () => void;
  player: PreviewPlayer;
  selectedClip: EditClip | undefined;
  editable: boolean;
  onSplit: () => void;
  remove: (() => void) | null;
}) {
  const { t } = useTranslation("dashboard");
  const { undo, redo } = useEditSession();
  return <div className="flex shrink-0 items-center gap-0.5 border-b px-2 py-1.5 max-md:gap-0 max-md:overflow-x-auto max-md:px-1 max-md:py-1 max-md:[&_button]:min-h-[40px] max-md:[&_button]:min-w-[40px]">
    {([
      [Undo2, t("script_action_undo"), undo],
      [Redo2, t("edit_redo"), redo],
    ] as const).map(([Icon, label, action]) =>
      <Button key={label} size="icon-sm" variant="ghost" disabled={!action} title={label} aria-label={label} onClick={action ?? undefined}>
        <Icon aria-hidden />
      </Button>)}
    <SplitButton player={player} clip={selectedClip} editable={editable} onSplit={onSplit} />
    <Button size="icon-sm" variant="ghost" disabled={!remove} title={t("edit_view_menu_delete")} aria-label={t("edit_view_menu_delete")} onClick={remove ?? undefined}>
      <Trash2 aria-hidden />
    </Button>
    <span className="mx-1 h-4 border-l max-md:hidden" />
    <Button size="icon-sm" variant={snap ? "secondary" : "ghost"} aria-pressed={snap}
      aria-label={t("edit_snap")} title={t("edit_snap")} onClick={toggleSnap}><Magnet /></Button>
    <GapMenu locate={locate} />
    <div className="ml-auto flex min-w-0 items-center max-md:shrink-0">
      <Button variant="ghost" size="icon-sm" aria-label={t("edit_zoom_out")} disabled={zoom === 0} onClick={() => setZoom(Math.ceil(zoom) - 1)}><Minus /></Button>
      <input type="range" data-testid="edit-zoom" step={0.05} aria-label={t("edit_zoom")} min={0} max={ZOOMS.length - 1}
        value={zoom} onChange={(event) => setZoom(event.target.valueAsNumber)} className="hidden w-24 min-w-0 @min-[440px]:block cursor-pointer accent-primary" />
      <Button variant="ghost" size="icon-sm" aria-label={t("edit_zoom_in")} disabled={zoom === ZOOMS.length - 1} onClick={() => setZoom(Math.floor(zoom) + 1)}><Plus /></Button>
    </div>
  </div>;
}
