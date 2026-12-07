import { useLayoutEffect, useMemo, useState, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import type { LucideIcon } from "lucide-react";
import { AudioLines, Clapperboard, Film, Grid2x2, Images, Scissors, Users, Zap } from "lucide-react";
import { Command, CommandGroup, CommandItem, CommandList } from "@/components/ui/command";
import { Popover, PopoverContent } from "@/components/ui/popover";
import { useAssistantStore } from "@/stores/assistant-store";
import type { SkillInfo } from "@/types";

const ICON_MAP: Record<string, LucideIcon> = {
  clapperboard: Clapperboard,
  images: Images,
  "grid-2x2": Grid2x2,
  film: Film,
  users: Users,
  scissors: Scissors,
  "audio-lines": AudioLines,
};

const CREATOR_SKILL_ORDER: readonly string[] = [
  "video-workflow",
  "generate-assets",
  "generate-storyboard",
  "generate-grid",
  "generate-video",
  "generate-narration-audio",
  "edit-video",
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

function skillLabel(t: TFunction, skillName: string): string | undefined {
  const value = t(`dashboard:skill_name_${skillName.replace(/-/g, "_")}`, { defaultValue: undefined });
  return typeof value === "string" && value.length > 0 ? value : undefined;
}

function skillDescription(t: TFunction, skill: SkillInfo): string {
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
    const ordered = sortSlashSkills(skills);
    if (!query) return ordered;
    const words = query.split(/\s+/);
    return ordered.filter((skill) => {
      const searchable = [skill.name, skillLabel(t, skill.name), skillDescription(t, skill)].join(" ").toLowerCase();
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
      // react-doctor-disable-next-line react-doctor/no-prop-callback-in-effect -- 回传的是 cmdk 自己生成的 DOM id（外部系统），本组件没有可提升的 state，只能在 DOM 落定后读出并通知输入框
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
                const label = skillLabel(t, skill.name);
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
