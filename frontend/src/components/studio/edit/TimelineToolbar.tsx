import { Eye, EyeOff, Magnet, Minus, Plus, Redo2, Scissors, Trash2, Undo2, Volume2, VolumeX } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { useEditSession } from "./edit-session";

export type LaneId = "video" | "narration" | "subtitles" | "bgm";
export type LaneState = Partial<Record<LaneId, boolean>>;
export const ZOOMS = [12, 24, 48, 96, 192];

export function LaneToggle({ lane, label, off, toggle }: { lane: LaneId; label: string; off: boolean; toggle: () => void }) {
  const { t } = useTranslation("dashboard");
  const audio = lane === "bgm" || lane === "narration";
  const Icon = audio ? off ? VolumeX : Volume2 : off ? EyeOff : Eye;
  const title = t(audio ? "edit_mute" : "edit_hide", { label });
  return <button type="button" onClick={toggle} aria-pressed={off} title={title} aria-label={title}
    className="focus-ring flex size-full min-w-0 cursor-pointer items-center justify-between gap-1 rounded-md px-2 text-xs hover:bg-muted aria-pressed:text-warn">
    <span className="truncate">{label}</span><Icon className="size-4 shrink-0" />
  </button>;
}

export function TimelineToolbar({ zoom, setZoom, snap, toggleSnap, split, remove }: {
  zoom: number; setZoom: (zoom: number) => void; snap: boolean; toggleSnap: () => void;
  split: (() => void) | null; remove: (() => void) | null;
}) {
  const { t } = useTranslation("dashboard");
  const { undo, redo } = useEditSession();
  return <div className="flex shrink-0 items-center gap-0.5 border-b px-2 py-1.5">
    {([
      [Undo2, t("script_action_undo"), undo],
      [Redo2, t("edit_redo"), redo],
      [Scissors, t("edit_split") + " (S)", split],
      [Trash2, t("edit_view_menu_delete"), remove],
    ] as const).map(([Icon, label, action]) =>
      <Button key={label} size="icon-sm" variant="ghost" disabled={!action} title={label} aria-label={label} onClick={action ?? undefined}>
        <Icon aria-hidden />
      </Button>)}
    <span className="mx-1 h-4 border-l" />
    <Button size="icon-sm" variant={snap ? "secondary" : "ghost"} aria-pressed={snap}
      aria-label={t("edit_snap")} title={t("edit_snap")} onClick={toggleSnap}><Magnet /></Button>
    <div className="ml-auto hidden items-center gap-2 px-2 text-xs text-muted-foreground @min-[355px]:flex">
      {(["video", "image", "placeholder"] as const).map((kind) => <span key={kind} title={t(`edit_kind_${kind}`)} className="flex items-center gap-1">
        <i className="size-2 rounded-xs" data-edit-kind={kind} /><span className="sr-only @min-[440px]:not-sr-only">{t(`edit_kind_${kind}`)}</span>
      </span>)}
    </div>
    <div className="ml-auto flex min-w-0 items-center">
      <Button variant="ghost" size="icon-sm" aria-label={t("edit_zoom_out")} disabled={zoom === 0} onClick={() => setZoom(Math.ceil(zoom) - 1)}><Minus /></Button>
      <input type="range" data-testid="edit-zoom" step={0.05} aria-label={t("edit_zoom")} min={0} max={ZOOMS.length - 1}
        value={zoom} onChange={(event) => setZoom(event.target.valueAsNumber)} className="w-24 min-w-0 cursor-pointer accent-primary" />
      <Button variant="ghost" size="icon-sm" aria-label={t("edit_zoom_in")} disabled={zoom === ZOOMS.length - 1} onClick={() => setZoom(Math.floor(zoom) + 1)}><Plus /></Button>
    </div>
  </div>;
}
