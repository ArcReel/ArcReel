import { useLayoutEffect, useMemo, useState, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import type { LucideIcon } from "lucide-react";
import { FileText, Images, Scissors, SlidersHorizontal, Users, Zap } from "lucide-react";
import { Command, CommandGroup, CommandItem, CommandList } from "@/components/ui/command";
import { Popover, PopoverContent } from "@/components/ui/popover";
import { useAssistantStore } from "@/stores/assistant-store";
import type { SkillInfo } from "@/types";

const ICON_MAP: Record<string, LucideIcon> = {
  "file-text": FileText,
  users: Users,
  images: Images,
  scissors: Scissors,
  "sliders-horizontal": SlidersHorizontal,
};

const CREATOR_SKILL_ORDER: readonly string[] = [
  "generate-script",
  "generate-assets",
  "generate-storyboard",
  "edit-video",
  "manage-project",
];

const DEVELOPER_LAST_SKILLS = new Set(["adapt-custom-endpoint"]);

function skillRank(name: string): [number, number, string] {
  if (DEVELOPER_LAST_SKILLS.has(name)) return [2, 0, name];
  const orderIndex = CREATOR_SKILL_ORDER.indexOf(name);
  if (orderIndex >= 0) return [0, orderIndex, name];
  return [1, 0, name];
}

export function sortSlashSkills(skills: readonly SkillInfo[]): SkillInfo[] {
  return [...skills].sort((a, b) => {
    const [aGroup, aIdx, aName] = skillRank(a.name);
    const [bGroup, bIdx, bName] = skillRank(b.name);
    if (aGroup !== bGroup) return aGroup - bGroup;
    if (aIdx !== bIdx) return aIdx - bIdx;
    return aName.localeCompare(bName);
  });
}

function skillLabel(t: TFunction, skill: SkillInfo): string | undefined {
  if (skill.scope !== "builtin") return undefined;
  const skillName = skill.name;
  const value = t(`dashboard:skill_name_${skillName.replace(/-/g, "_")}`, { defaultValue: "" });
  return typeof value === "string" && value.length > 0 ? value : undefined;
}

function skillDescription(t: TFunction, skill: SkillInfo): string {
  if (skill.scope !== "builtin") return skill.description;
  const value = t(`dashboard:skill_desc_${skill.name.replace(/-/g, "_")}`, { defaultValue: "" });
  return typeof value === "string" && value.length > 0 ? value : skill.description;
}

export function isCommittedSlashCommand(filter: string, skills: readonly SkillInfo[]): boolean {
  const firstSpace = filter.search(/\s/);
  return firstSpace >= 0 && skills.some((skill) => skill.name === filter.slice(0, firstSpace));
}

export function useSlashCommands(filter: string | null): SkillInfo[] {
  const { t } = useTranslation("dashboard");
  const skills = useAssistantStore((s) => s.skills);
  return useMemo(() => {
    if (filter === null || isCommittedSlashCommand(filter, skills)) return [];
    const query = filter.trim().toLowerCase();
    const ordered = sortSlashSkills(skills.filter(skill => skill.user_invocable !== false));
    if (!query) return ordered;
    const words = query.split(/\s+/);
    return ordered.filter((skill) => {
      const searchable = [skill.name, skillLabel(t, skill), skillDescription(t, skill)].join(" ").toLowerCase();
      return words.every((word) => searchable.includes(word));
    });
  }, [filter, skills, t]);
}

interface SlashCommandMenuProps {
  anchor: RefObject<HTMLElement | null>;
  skills: SkillInfo[];
  active: string | undefined;
  onActiveChange: (name: string) => void;
  onSelect: (command: string) => void;
  onClose: () => void;
  onIdsChange: (listId: string | undefined, activeId: string | undefined) => void;
}


export function SlashCommandMenu({
  anchor,
  skills,
  active,
  onActiveChange,
  onSelect,
  onClose,
  onIdsChange,
}: SlashCommandMenuProps) {
  const { t } = useTranslation("dashboard");
  const open = skills.length > 0;
  const activeName = useMemo(
    () => (active && skills.some((skill) => skill.name === active) ? active : skills[0]?.name),
    [active, skills],
  );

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
        className="w-(--anchor-width)"
      >
        <Command
          shouldFilter={false}
          loop
          value={activeName ?? ""}
          onValueChange={onActiveChange}
          label={t("slash_menu_label")}
          className="-m-1.5"
        >
          <CommandList ref={setList} label={t("slash_menu_label")}>
            <CommandGroup>
              {skills.map((skill) => {
                const Icon = (skill.icon && ICON_MAP[skill.icon]) || Zap;
                const label = skillLabel(t, skill);
                const description = skillDescription(t, skill);
                return (
                  <CommandItem
                    key={skill.name}
                    value={skill.name}
                    onSelect={() => onSelect(`/${skill.name}`)}
                    onMouseDown={(event) => event.preventDefault()}
                    className="items-start"
                  >
                    <Icon aria-hidden className="mt-0.5 text-primary" />
                    <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                      <span className="truncate">
                        {label ?? `/${skill.name}`}
                        {label && <span className="ml-1.5 text-muted-foreground">/{skill.name}</span>}
                      </span>
                      <span className="truncate text-xs text-muted-foreground">{description}</span>
                    </span>
                    {skill.scope !== "builtin" && skill.scope !== "user" && (
                      <span className="shrink-0 text-xs text-muted-foreground">{t(`skills_scope_${skill.scope}`)}</span>
                    )}
                  </CommandItem>
                );
              })}
            </CommandGroup>
          </CommandList>
        </Command>
      </PopoverContent>
    </Popover>
  );
}
