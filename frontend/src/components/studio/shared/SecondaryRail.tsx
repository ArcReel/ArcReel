import { useState, type ReactNode } from "react";
import { ChevronDown } from "lucide-react";
import { Link } from "wouter";
import { cn } from "cn";

import { MobileSheet } from "@/components/studio/mobile/MobileSheet";
import { useIsMobile } from "@/hooks/useIsMobile";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";

export interface SecondaryRailItem {
  id: string;
  label: string;
  description?: string;
  icon: ReactNode;
  href: string;
}

export interface SecondaryRailGroup {
  id: string;
  label: string;
  items: SecondaryRailItem[];
  action?: SecondaryRailItem;
  emptyText?: string;
}

interface SecondaryRailProps {
  label: string;
  groups: SecondaryRailGroup[];
  activeId: string | null;
  replace?: boolean;
  className?: string;
}

export function SecondaryRail(props: SecondaryRailProps) {
  const { label, groups, activeId, replace, className } = props;
  if (useIsMobile()) return <MobileRail {...props} />;
  return (
    <nav
      aria-label={label}
      className={cn("relative w-14 shrink-0 overflow-y-auto m-2 mr-0 rounded-xl bg-muted/50 @5xl/page:w-66", className)}
    >
      <div className="hidden px-3 py-4 @5xl/page:block">
        <RailGroups {...props} />
      </div>

      <div className="flex flex-col gap-3 px-2 py-3 @5xl/page:hidden">
        {groups.map((group, index) => (
          <ul
            key={group.id}
            aria-label={group.label}
            className={cn("flex flex-col items-center gap-1", index > 0 && "border-t border-border pt-3")}
          >
            {[...group.items, ...(group.action ? [group.action] : [])].map((item) => (
              <li key={item.id}>
                <CompactItem item={item} active={item.id === activeId} replace={replace} />
              </li>
            ))}
          </ul>
        ))}
      </div>
    </nav>
  );
}

function activeGroup({ groups, activeId }: SecondaryRailProps) {
  return groups.find(
    (group) => group.items.some((item) => item.id === activeId) || group.action?.id === activeId,
  );
}

function MobileRail(props: SecondaryRailProps) {
  const { label, groups, activeId, className } = props;
  const [open, setOpen] = useState(false);
  const selectedGroup = activeGroup(props);
  const active = selectedGroup?.action?.id === activeId
    ? selectedGroup.action
    : selectedGroup?.items.find((item) => item.id === activeId);
  const description = selectedGroup
    ? `${selectedGroup.label} · ${selectedGroup.items.length}`
    : groups.reduce((count, group) => count + group.items.length, 0);
  return (
    <nav aria-label={label} className={cn("min-w-0", className)}>
      <button
        type="button"
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
        className="sg-press flex min-h-[44px]! w-full items-center gap-2.5 rounded-xl bg-muted/60 px-3 py-1.5 text-left text-sm duration-150 focus-visible:ring-3 focus-visible:ring-ring/50"
      >
        <span aria-hidden className="shrink-0 text-primary">{active?.icon}</span>
        <span className="flex min-w-0 flex-1 flex-col">
          <span className="truncate font-medium">{active?.label ?? label}</span>
          <span className="truncate text-xs text-muted-foreground">
            {active?.description ?? description}
          </span>
        </span>
        <ChevronDown aria-hidden className="size-4 shrink-0 text-muted-foreground" />
      </button>
      <MobileSheet side="bottom" height="tall" scrollable open={open} onOpenChange={setOpen} aria-label={label}>
        <div className="px-4 pb-4">
          <h2 className="mb-3 text-base font-semibold">{label}</h2>
          <RailGroups {...props} onSelect={() => setOpen(false)} />
        </div>
      </MobileSheet>
    </nav>
  );
}

function RailGroups(props: SecondaryRailProps & { onSelect?: () => void }) {
  const { groups, activeId, replace, onSelect } = props;
  const [chosenTab, setChosenTab] = useState<string | null>(null);
  const tab = chosenTab ?? activeGroup(props)?.id ?? groups[0]?.id;
  return groups.length > 1 ? (
    <Tabs value={tab} onValueChange={(value: string) => setChosenTab(value)}>
      <TabsList className="w-full">
        {groups.map((group) => (
          <TabsTrigger key={group.id} value={group.id}>
            {group.label}
            <span className="tabular-nums">{group.items.length}</span>
          </TabsTrigger>
        ))}
      </TabsList>
      {groups.map((group) => (
        <TabsContent key={group.id} value={group.id}>
          <SecondaryRailList group={group} activeId={activeId} replace={replace} onSelect={onSelect} />
        </TabsContent>
      ))}
    </Tabs>
  ) : (
    groups[0] && <SecondaryRailList group={groups[0]} activeId={activeId} replace={replace} onSelect={onSelect} />
  );
}

export function SecondaryRailList({
  group,
  activeId,
  replace,
  onSelect,
}: {
  group: SecondaryRailGroup;
  activeId: string | null;
  replace?: boolean;
  onSelect?: () => void;
}) {
  return (
    <ul aria-label={group.label} className="flex flex-col gap-0.5">
      {group.items.length === 0 && group.emptyText && (
        <li className="px-2.5 py-1 text-xs text-muted-foreground">{group.emptyText}</li>
      )}
      {[...group.items, ...(group.action ? [group.action] : [])].map((item) => {
        const active = item.id === activeId;
        return (
          <li key={item.id}>
            <Link
              href={item.href}
              onClick={onSelect}
              replace={replace}
              aria-current={active ? "page" : undefined}
              className={cn(
                "flex min-h-8 max-md:min-h-[44px] items-center gap-2.5 rounded-lg px-2.5 py-2 text-sm transition-colors outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
                active
                  ? "bg-card font-medium text-foreground shadow-sm"
                  : "text-subtle-foreground hover:bg-muted/50 hover:text-foreground",
              )}
            >
              <span aria-hidden className="flex shrink-0 text-muted-foreground">
                {item.icon}
              </span>
              <span className="flex min-w-0 flex-1 flex-col">
                <TruncatedText text={item.label} focusable={false} />
                {item.description && (
                  <span className="truncate text-xs text-muted-foreground">{item.description}</span>
                )}
              </span>
            </Link>
          </li>
        );
      })}
    </ul>
  );
}

function CompactItem({ item, active, replace }: { item: SecondaryRailItem; active: boolean; replace?: boolean }) {
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <Link
            href={item.href}
            replace={replace}
            aria-current={active ? "page" : undefined}
            className={cn(
              "flex size-10 items-center justify-center rounded-md transition-colors outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
              active ? "bg-card font-medium text-foreground shadow-sm" : "text-muted-foreground hover:bg-muted/50 hover:text-foreground",
            )}
          />
        }
      >
        <span aria-hidden className="flex">
          {item.icon}
        </span>
        <span className="sr-only">{item.label}</span>
        {item.description && <span className="sr-only"> {item.description}</span>}
      </TooltipTrigger>
      <TooltipContent side="right">
        <span className="flex flex-col">
          <span>{item.label}</span>
          {item.description && <span className="text-background/70">{item.description}</span>}
        </span>
      </TooltipContent>
    </Tooltip>
  );
}
