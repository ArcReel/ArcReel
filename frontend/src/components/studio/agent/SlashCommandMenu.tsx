import { useLayoutEffect, useMemo, useState, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import { Minimize2, Plus } from "lucide-react";
import { Command, CommandGroup, CommandItem, CommandList } from "@/components/ui/command";
import { Popover, PopoverContent } from "@/components/ui/popover";
import { useAssistantStore } from "@/stores/assistant-store";
import type { SkillInfo } from "@/types";
import { resolveSkillIcon } from "../shared/skills/skill-icons";

export const MANAGE_SKILLS = "@manage";
const WORKFLOW = [
  "generate-script", "prepare-assets", "generate-assets", "generate-storyboard",
  "generate-video", "edit-video", "skill-creator",
];
const GROUPS = ["slash_commands", "slash_builtin", "slash_custom", "slash_engine"] as const;

export function slashTriggerOf(skill: SkillInfo): string {
  return skill.trigger || `/${skill.name}`;
}

export function slashKeyOf(skill: SkillInfo): string {
  return skill.skill_id ?? `${skill.kind ?? "skill"}:${skill.name}`;
}

function scopeOf({ scope }: SkillInfo) {
  return scope === "unmanaged" || scope === "user" ? "engine" : scope;
}

function groupOf(skill: SkillInfo) {
  if (skill.kind === "command") return 0;
  const scope = scopeOf(skill);
  return scope === "builtin" ? 1 : scope === "engine" ? 3 : 2;
}

function rank(skill: SkillInfo) {
  if (skill.scope !== "builtin") return skill.scope === "global" ? 1 : 0;
  const index = WORKFLOW.indexOf(skill.name);
  return index < 0 ? WORKFLOW.length : index;
}

export function sortSlashSkills(skills: readonly SkillInfo[]): SkillInfo[] {
  return [...skills].sort((a, b) => groupOf(a) - groupOf(b) || rank(a) - rank(b) || a.name.localeCompare(b.name));
}

function skillLabel(t: TFunction, skill: SkillInfo): string {
  if (skill.kind === "command" && skill.name === "compact") return t("dashboard:slash_cmd_compact_name");
  const title = skill.metadata?.title || skill.title;
  if (title) return title;
  if (skill.scope !== "builtin") return skill.name.replace(/[-_]+/g, " ").replace(/^./, c => c.toUpperCase());
  return t(`dashboard:skill_name_${skill.name.replace(/-/g, "_")}`, { defaultValue: skill.name });
}

function skillDescription(t: TFunction, skill: SkillInfo): string {
  if (skill.kind === "command" && skill.name === "compact") return t("dashboard:slash_cmd_compact_desc");
  if (skill.scope !== "builtin") return skill.short_description || skill.description;
  return t(`dashboard:skill_desc_${skill.name.replace(/-/g, "_")}`, { defaultValue: skill.description });
}

function scoreField(raw: string | undefined, query: string, base: number, fuzzy?: number) {
  if (!raw) return Infinity;
  const value = raw.toLowerCase();
  if (value === query) return base;
  if (value.startsWith(query)) return base + 2;
  if (value.split(/[-_/\s:]/).some(word => word.startsWith(query))) return base + 4;
  if (value.includes(query)) return base + 6;
  if (fuzzy === undefined) return Infinity;
  let cursor = 0;
  for (const char of query) {
    cursor = value.indexOf(char, cursor) + 1;
    if (!cursor) return Infinity;
  }
  return fuzzy;
}

function scoreProviderSkill(t: TFunction, skill: SkillInfo, query: string) {
  const trigger = slashTriggerOf(skill).slice(1);
  return Math.min(
    scoreField(trigger, query, 0, 100),
    trigger === skill.name ? Infinity : scoreField(skill.name, query, 3, 100),
    scoreField(skillLabel(t, skill), query, 1, 110),
    scoreField(skill.short_description, query, 20),
    scoreField(skillDescription(t, skill), query, 30),
    scoreField(skill.description, query, 30),
    skill.kind === "command" ? Infinity : scoreField(scopeOf(skill), query, 40),
  );
}

export function isCommittedSlashCommand(filter: string, skills: readonly SkillInfo[]): boolean {
  const firstSpace = filter.search(/\s/);
  if (firstSpace < 0) return false;
  const token = filter.slice(0, firstSpace);
  return skills.some(skill => skill.name === token || slashTriggerOf(skill).slice(1) === token);
}

interface SlashContext {
  atStart: boolean;
  hasAttachments: boolean;
  hasSession: boolean;
}

export function useSlashCommands(filter: string | null, { atStart, hasAttachments, hasSession }: SlashContext): SkillInfo[] {
  const { t } = useTranslation("dashboard");
  const skills = useAssistantStore((s) => s.skills);
  return useMemo(() => {
    if (filter === null || isCommittedSlashCommand(filter, skills)) return [];
    const query = filter.trim().toLowerCase();
    const visible = skills.filter(skill => {
      if (skill.user_invocable === false) return false;
      if (skill.kind !== "command") return true;
      return atStart && !hasAttachments && (skill.name !== "compact" || hasSession);
    });
    if (!query) return sortSlashSkills(visible);
    const words = query.split(/\s+/);
    return visible.map(skill => ({
      skill,
      score: words.reduce((total, word) => total + scoreProviderSkill(t, skill, word), 0),
    }))
      .filter(({ score }) => Number.isFinite(score))
      .sort((a, b) => a.score - b.score
        || groupOf(a.skill) - groupOf(b.skill)
        || rank(a.skill) - rank(b.skill)
        || skillLabel(t, a.skill).localeCompare(skillLabel(t, b.skill))
        || a.skill.name.localeCompare(b.skill.name))
      .map(({ skill }) => skill);
  }, [filter, skills, t, atStart, hasAttachments, hasSession]);
}

interface SlashCommandMenuProps {
  anchor: RefObject<HTMLElement | null>;
  skills: SkillInfo[];
  searching: boolean;
  onManage: () => void;
  active: string | undefined;
  onActiveChange: (name: string) => void;
  onSelect: (skill: SkillInfo) => void;
  onClose: () => void;
  onIdsChange: (listId: string | undefined, activeId: string | undefined) => void;
}

export function SlashCommandMenu({
  anchor,
  skills,
  searching,
  onManage,
  active,
  onActiveChange,
  onSelect,
  onClose,
  onIdsChange,
}: SlashCommandMenuProps) {
  const { t } = useTranslation("dashboard");
  const open = skills.length > 0;
  const groups = searching ? [skills] : GROUPS.map((_, index) => skills.filter(skill => groupOf(skill) === index));
  const activeKey = active === MANAGE_SKILLS || skills.some(skill => slashKeyOf(skill) === active)
    ? active
    : skills[0] && slashKeyOf(skills[0]);

  // cmdk 给列表与选项生成自己的 id，并在自己的提交里异步更新选中项；输入框要引用它们，只能等 DOM
  // 落定后读出来。弹层在打开后的下一次提交才挂上列表，所以列表元素记在 state 里，挂上后监听变化
  const [list, setList] = useState<HTMLDivElement | null>(null);
  useLayoutEffect(() => {
    if (!open || !list) {
      onIdsChange(undefined, undefined);
      return;
    }
    const sync = () => {
      const activeItem = list.querySelector<HTMLElement>('[cmdk-item][aria-selected="true"]');
      onIdsChange(list.id || undefined, activeItem?.id || undefined);
      activeItem?.scrollIntoView?.({ block: "nearest" });
    };
    sync();
    const observer = new MutationObserver(sync);
    observer.observe(list, { subtree: true, childList: true, attributes: true, attributeFilter: ["aria-selected"] });
    return () => observer.disconnect();
  }, [open, list, onIdsChange]);

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        if (!next) onClose();
      }}
    >
      <PopoverContent
        anchor={anchor}
        side="top"
        align="start"
        sideOffset={6}
        initialFocus={false}
        finalFocus={false}
        className="w-(--anchor-width) p-1"
      >
        <Command
          shouldFilter={false}
          loop
          value={activeKey ?? ""}
          onValueChange={onActiveChange}
          label={t("slash_menu_label")}
          className="p-0"
        >
          <CommandList ref={setList} label={t("slash_menu_label")}
            className="max-h-[min(30rem,55vh)] scroll-pb-9 overscroll-contain">
            {groups.map((group, index) => group.length > 0 && (
              <CommandGroup key={GROUPS[index]} heading={searching ? undefined : t(GROUPS[index])} className="p-0">
                {group.map(skill => {
                  const Icon = skill.kind === "command" ? Minimize2 : resolveSkillIcon(skill.name, skill.icon).Icon;
                  return (
                    <CommandItem
                      key={slashKeyOf(skill)}
                      value={slashKeyOf(skill)}
                      onSelect={() => onSelect(skill)}
                      onMouseDown={(event) => event.preventDefault()}
                      className="items-start gap-2 px-2 py-1 [&>svg:last-child]:hidden"
                    >
                      <Icon aria-hidden className="mt-0.5 text-primary" />
                      <span className="min-w-0 flex-1">
                        <span className="flex items-center gap-1.5 leading-5">
                          <span className="truncate font-medium">{skillLabel(t, skill)}</span>
                          <span className="truncate font-mono text-xs text-muted-foreground">{slashTriggerOf(skill)}</span>
                          {skill.argument_hint && (
                            <span className="truncate text-xs text-muted-foreground">
                              {skill.argument_hint === "[instructions]" ? t("slash_cmd_instructions") : skill.argument_hint}
                            </span>
                          )}
                          {skill.kind !== "command" && (searching || skill.scope !== "builtin") && (
                            <span className="ml-auto shrink-0 rounded-full bg-muted px-1.5 text-[10px] leading-4 text-muted-foreground">
                              {skill.native_scope || t(`skills_scope_${scopeOf(skill)}`)}
                            </span>
                          )}
                        </span>
                        <span className="block truncate text-xs text-muted-foreground">{skillDescription(t, skill)}</span>
                      </span>
                    </CommandItem>
                  );
                })}
              </CommandGroup>
            ))}
            <CommandItem value={MANAGE_SKILLS} onSelect={onManage} onMouseDown={event => event.preventDefault()}
              className="sticky bottom-0 rounded-none border-t bg-popover px-2 py-2 text-xs text-muted-foreground [&>svg:last-child]:hidden">
              <Plus aria-hidden />{t("slash_manage")}
            </CommandItem>
          </CommandList>
        </Command>
      </PopoverContent>
    </Popover>
  );
}
