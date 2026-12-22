import { useState } from "react";
import { useTranslation } from "react-i18next";
import {
  BookOpen, Camera, ChevronDown, Clapperboard, Code, Compass, FileText, Film, Images, Layers,
  Lightbulb, Mic, Music, Palette, Scissors, Sparkles, Terminal, Users, Video, Wand, Wrench, Zap,
} from "lucide-react";
import { type Document, isMap, isScalar, parseDocument, Scalar, visit } from "yaml";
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

const iconPattern = /^[a-z0-9][a-z0-9-]{0,31}$/;

function resolvedFields(doc: Document) {
  const parsed = doc.toJS({ maxAliasCount: 64 }) as Record<string, unknown>;
  const metadata = parsed.metadata;
  const metadataIcon = metadata !== null && typeof metadata === "object" &&
    !Array.isArray(metadata) && "icon" in metadata;
  const value = metadataIcon ? metadata.icon : parsed.icon;
  const name = typeof value === "string" ? value.trim().toLowerCase() : "";
  return { metadataIcon, metadata, rootIcon: "icon" in parsed, icon: iconPattern.test(name) ? name : null };
}

function frontmatter(markdown: string) {
  const match = /^(\uFEFF?---(\r?\n))([\s\S]*?\n)---(?=\r?\n|$)/.exec(markdown);
  if (!match) return null;
  const [, start, newline, source] = match;
  const doc = parseDocument(source, { merge: true });
  if (doc.errors.length || !isMap(doc.contents)) return null;
  try {
    return { start, newline, source, doc, root: doc.contents, ...resolvedFields(doc) };
  } catch {
    // Unresolved aliases and excessive expansion make the header unsafe to edit.
    return null;
  }
}

export function readFrontmatterIcon(markdown: string): string | null {
  return frontmatter(markdown)?.icon ?? null;
}

export function writeFrontmatterIcon(markdown: string, icon: string | null): string {
  const header = frontmatter(markdown);
  if (!header || (icon !== null && !iconPattern.test(icon))) return markdown;
  const { start, newline, source, doc, root, metadataIcon, rootIcon } = header;
  if (!icon && !metadataIcon && !rootIcon) return markdown;
  const metadata = root.get("metadata", true);
  const map = metadataIcon ? (isMap(metadata) ? metadata : null) : root;
  const node = map?.get("icon", true);
  const body = markdown.slice(start.length + source.length);

  // Keep hand formatting when a local edit round-trips without exposing an inherited icon.
  let patch: string | undefined;
  if (!node && icon && !metadataIcon && !root.flow && !/^\.\.\.[ \t]*$/m.test(source)) {
    const offset = root.range[0];
    const indent = source.slice(source.lastIndexOf("\n", offset - 1) + 1, offset);
    if (/^[ \t]*$/.test(indent)) patch = source + indent + "icon: " + icon + newline;
  } else if (isScalar(node) && !node.anchor && node.range && node.range[1] > node.range[0] &&
      !source.slice(node.range[0], node.range[1]).includes("\n")) {
    const [from, to] = node.range;
    if (icon) patch = source.slice(0, from) + icon + source.slice(to);
    else if (!map?.flow && !(metadataIcon && rootIcon)) {
      const line = source.lastIndexOf("\n", from - 1) + 1;
      const tail = source.slice(to);
      if (/^[ \t]*icon:[ \t]*$/.test(source.slice(line, from))) {
        patch = source.slice(0, line) + (/^[ \t]*#/.test(tail) ? tail : tail.replace(/^[ \t]*\r?\n/, ""));
      }
    }
  }
  if (patch !== undefined) {
    const candidate = start + patch + body;
    const checked = frontmatter(candidate);
    if (checked?.icon === icon && (icon || (!checked.metadataIcon && !checked.rootIcon))) return candidate;
  }

  // Materialize references before changing an anchor so unrelated fields keep their values.
  const targets = icon ? [node] : [node, root.get("icon", true)];
  for (const target of targets) {
    if (!isScalar(target) || !target.anchor) continue;
    visit(root, {
      Alias(_, alias) {
        if (alias.resolve(doc) === target) return new Scalar(target.value);
      },
    });
  }
  if (metadataIcon && !isMap(metadata)) doc.set("metadata", doc.createNode(header.metadata));
  if (icon) doc.setIn(metadataIcon ? ["metadata", "icon"] : ["icon"], icon);
  else {
    if (metadataIcon) doc.deleteIn(["metadata", "icon"]);
    root.delete("icon");
    const inherited = resolvedFields(doc);
    if (inherited.metadataIcon) doc.setIn(["metadata", "icon"], null);
    else if (inherited.rootIcon) doc.set("icon", null);
  }
  return start + doc.toString({ lineWidth: 0 }).replace(/\n/g, newline) + body;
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
