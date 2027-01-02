import { useState } from "react";
import { useTranslation } from "react-i18next";
import { ArrowUpRight, ChevronDown, ImageOff, Minus, Plus } from "lucide-react";
import { cn } from "cn";
import { API } from "@/api";
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from "@/components/ui/popover";
import { useProjectsStore } from "@/stores/projects-store";
import { VIEW_SLOTS, type ReferenceViews, type ShotViewChoice } from "@/types/assets/asset-sheet";
import { useStudio } from "../studio-context";
import { selectedViews, setViews, viewPath, type ViewSource } from "./shot-views";

const choices = ["front", ...VIEW_SLOTS] as const;

export function CharacterViewPicker({ name, source, selection, onChange, disabled }: {
  name: string;
  source: ViewSource;
  selection?: ReferenceViews | null;
  onChange: (next: ReferenceViews | null) => void;
  disabled?: boolean;
}) {
  const { t } = useTranslation("assets");
  const { location, openFocus } = useStudio();
  const [open, setOpen] = useState(false);
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);
  const active = selectedViews(name, source, selection).map(({ slot }) => slot);
  const label = (slot: ShotViewChoice) => t(`views_${slot}`);
  const title = t("views_choose", { name });
  const custom = active.length > 1 || active[0] !== "front";
  const choose = (slots: ShotViewChoice[]) => {
    onChange(setViews(selection, name, slots));
    setOpen(false);
  };
  return <Popover open={open} onOpenChange={setOpen}>
    <PopoverTrigger
      data-testid={`shot-view-picker-trigger-${name}`}
      disabled={disabled} aria-label={title} title={title}
      className={cn("inline-flex h-6 shrink-0 items-center gap-0.5 rounded-full px-1 text-[11px] text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-50",
        custom && "bg-primary/10 px-1.5 font-medium text-primary")}>
      {custom && active.map(label).join("+")}<ChevronDown className="size-3.5" />
    </PopoverTrigger>
    <PopoverContent align="end" className="glass-surface w-80 gap-2 rounded-xl p-3">
      <div className="flex items-center justify-between gap-2">
        <PopoverTitle className="truncate text-xs font-semibold">{name}</PopoverTitle>
        <span className="shrink-0 text-[11px] text-muted-foreground">{t("views_limit")}</span>
      </div>
      <div className="grid grid-cols-4 gap-1.5">
        {choices.map((slot) => {
          const path = viewPath(source, slot);
          const selected = active.includes(slot);
          const angle = label(slot);
          const toggle = t(selected ? "views_remove" : "views_add", { angle });
          return <div key={slot} className="relative">
            <button type="button" disabled={!path || disabled} aria-pressed={selected}
              data-testid={`shot-view-option-${slot}`} onClick={() => choose([slot])}
              className="group grid w-full gap-1 text-[11px] leading-tight text-muted-foreground aria-pressed:font-semibold aria-pressed:text-primary disabled:opacity-55">
              <span className="flex aspect-[3/4] items-center justify-center overflow-hidden rounded-md border border-border/70 bg-muted/50 group-enabled:group-hover:border-primary group-aria-pressed:ring-2 group-aria-pressed:ring-primary">
                {path ? <img alt="" className="size-full object-cover" src={API.getFileUrl(location.project, path, fingerprint(path), { width: 160 })} />
                  : <ImageOff className="size-4" />}
              </span>
              {angle}
            </button>
            {path && (selected ? active.length > 1 : active.length < 2) && <button type="button"
              disabled={disabled} data-testid={`shot-view-toggle-multi-${slot}`} aria-label={toggle} title={toggle}
              className="absolute top-1 right-1 grid size-5 place-items-center rounded-full border bg-background/95 text-foreground shadow-sm hover:bg-primary hover:text-primary-foreground"
              onClick={() => choose(selected ? active.filter((item) => item !== slot) : [...active, slot])}>
              {selected ? <Minus className="size-3" /> : <Plus className="size-3" />}
            </button>}
          </div>;
        })}
      </div>
      {choices.some((slot) => !viewPath(source, slot)) && <div className="flex items-center justify-between gap-2 border-t border-border/60 pt-2 text-[11px] text-muted-foreground">
        {t("views_missing")}
        <button type="button" className="inline-flex shrink-0 items-center text-primary hover:underline"
          onClick={() => { setOpen(false); openFocus({ kind: "asset", asset_type: "character", asset_id: name }); }}>
          {t("views_open")}<ArrowUpRight className="size-3" />
        </button>
      </div>}
    </PopoverContent>
  </Popover>;
}
