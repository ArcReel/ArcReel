import { useState } from "react";
import { useTranslation } from "react-i18next";
import {
  BookOpen, Camera, ChevronDown, Clapperboard, Code, Compass, FileText, Film, Images, Layers,
  Lightbulb, Mic, Music, Palette, Scissors, Sparkles, Terminal, Users, Video, Wand, Wrench, Zap,
} from "lucide-react";
import { cn } from "cn";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

const amber = "bg-amber-500/12 text-amber-800 ring-amber-500/20 dark:text-amber-300";
const teal = "bg-teal-500/12 text-teal-800 ring-teal-500/20 dark:text-teal-300";
const violet = "bg-violet-500/12 text-violet-700 ring-violet-500/20 dark:text-violet-300";
const sage = "bg-emerald-500/12 text-emerald-800 ring-emerald-500/20 dark:text-emerald-300";
const sky = "bg-sky-500/12 text-sky-800 ring-sky-500/20 dark:text-sky-300";

export const SKILL_ICON_OPTIONS = [
  { name: "file-text", Icon: FileText, tint: amber },
  { name: "book-open", Icon: BookOpen, tint: amber },
  { name: "lightbulb", Icon: Lightbulb, tint: amber },
  { name: "clapperboard", Icon: Clapperboard, tint: teal },
  { name: "film", Icon: Film, tint: teal },
  { name: "video", Icon: Video, tint: teal },
  { name: "camera", Icon: Camera, tint: teal },
  { name: "images", Icon: Images, tint: violet },
  { name: "palette", Icon: Palette, tint: violet },
  { name: "scissors", Icon: Scissors, tint: violet },
  { name: "music", Icon: Music, tint: violet },
  { name: "mic", Icon: Mic, tint: violet },
  { name: "layers", Icon: Layers, tint: sage },
  { name: "users", Icon: Users, tint: sage },
  { name: "compass", Icon: Compass, tint: sage },
  { name: "sparkles", Icon: Sparkles, tint: amber },
  { name: "wand", Icon: Wand, tint: amber },
  { name: "zap", Icon: Zap, tint: amber },
  { name: "wrench", Icon: Wrench, tint: sky },
  { name: "terminal", Icon: Terminal, tint: sky },
  { name: "code", Icon: Code, tint: sky },
] as const;

export function resolveSkillIcon(name: string, icon?: string | null) {
  const option = SKILL_ICON_OPTIONS.find(item => item.name === icon);
  if (option) return option;
  let hash = 0;
  for (const char of name) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
  return SKILL_ICON_OPTIONS[hash % SKILL_ICON_OPTIONS.length];
}

export function SkillIconBadge({ name, icon, size = "md" }: {
  name: string;
  icon?: string | null;
  size?: "sm" | "md";
}) {
  const option = resolveSkillIcon(name, icon);
  return <span aria-hidden data-skill-icon={option.name} className={cn(
    "inline-grid shrink-0 place-items-center ring-1 ring-inset", option.tint,
    size === "sm" ? "size-8 rounded-lg" : "size-11 rounded-xl",
  )}>
    <option.Icon className={size === "sm" ? "size-4" : "size-5"} />
  </span>;
}

export function SkillIconPicker({ name, value, disabled, onChange }: {
  name: string;
  value: string | null;
  disabled: boolean;
  onChange: (icon: string | null) => void;
}) {
  const { t } = useTranslation("dashboard");
  const [open, setOpen] = useState(false);
  function select(icon: string | null) {
    onChange(icon);
    setOpen(false);
  }
  return <Popover open={open} onOpenChange={setOpen}>
    <PopoverTrigger render={<Button variant="ghost" size="sm" disabled={disabled} className="h-auto gap-2 px-1" />}>
      <SkillIconBadge name={name} icon={value} size="sm" />
      {t("skills_icon")}
      <span className="text-xs font-normal text-muted-foreground">{value || t("skills_icon_auto")}</span>
      <ChevronDown className="size-3.5 text-muted-foreground" />
    </PopoverTrigger>
    <PopoverContent align="start" aria-label={t("skills_icon")} className="w-fit gap-2 p-2">
      <div className="grid grid-cols-7 gap-1">
        {SKILL_ICON_OPTIONS.map(option => (
          <button type="button" key={option.name} aria-pressed={option.name === value} aria-label={option.name}
            title={option.name} onClick={() => select(option.name)}
            className="grid size-10 place-items-center rounded-xl hover:bg-muted focus-visible:ring-2 aria-pressed:ring-2 aria-pressed:ring-primary">
            <SkillIconBadge name={name} icon={option.name} size="sm" />
          </button>
        ))}
      </div>
      <Button variant="ghost" size="sm" onClick={() => select(null)}>{t("skills_icon_auto")}</Button>
    </PopoverContent>
  </Popover>;
}
