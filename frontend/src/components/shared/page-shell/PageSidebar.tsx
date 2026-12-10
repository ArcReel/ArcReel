import { useId, type ReactNode } from "react";
import { ChevronRight, type LucideIcon } from "lucide-react";
import { Link } from "wouter";
import { cn } from "cn";

export interface PageSidebarItem {
  id: string;
  label: string;
  icon: LucideIcon;
  href: string;
  badge?: ReactNode;
  onboardingAnchor?: string;
}

export interface PageSidebarGroupCollapse {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  collapsedBadge?: ReactNode;
}

export interface PageSidebarGroup {
  id: string;
  label?: string;
  items: PageSidebarItem[];
  collapse?: PageSidebarGroupCollapse;
}

interface PageSidebarProps {
  label: string;
  groups: PageSidebarGroup[];
  activeId: string;
  replace?: boolean;
}

export function PageSidebar({ label, groups, activeId, replace }: PageSidebarProps) {
  return (
    <nav
      aria-label={label}
      className="relative flex w-50 shrink-0 flex-col gap-5 overflow-y-auto border-r border-border px-3 py-4 xl:w-56"
    >
      {groups.map((group) => (
        <SidebarGroup key={group.id} group={group} activeId={activeId} replace={replace} />
      ))}
    </nav>
  );
}

function SidebarGroup({
  group,
  activeId,
  replace,
}: {
  group: PageSidebarGroup;
  activeId: string;
  replace?: boolean;
}) {
  const labelId = useId();
  const listId = useId();
  const { collapse } = group;
  const open = collapse ? collapse.open : true;
  return (
    <div className={cn("flex flex-col gap-1", collapse && "mt-auto border-t border-border pt-3")}>
      {collapse ? (
        <button
          type="button"
          id={labelId}
          aria-expanded={open}
          aria-controls={open ? listId : undefined}
          onClick={() => collapse.onOpenChange(!open)}
          className="flex min-h-7 items-center gap-1.5 rounded-md px-2 text-xs font-medium text-muted-foreground transition-colors outline-none hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring/50"
        >
          <ChevronRight aria-hidden className={cn("size-3.5 shrink-0 transition-transform", open && "rotate-90")} />
          <span className="min-w-0 flex-1 text-left">{group.label}</span>
          {!open && collapse.collapsedBadge}
        </button>
      ) : (
        group.label && (
          <p id={labelId} className="px-2 text-xs font-medium text-muted-foreground">
            {group.label}
          </p>
        )
      )}
      {open && (
        <ul id={listId} aria-labelledby={group.label ? labelId : undefined} className="flex flex-col gap-0.5">
          {group.items.map((item) => {
            const active = item.id === activeId;
            const Icon = item.icon;
            return (
              <li key={item.id}>
                <Link
                  href={item.href}
                  replace={replace}
                  aria-current={active ? "page" : undefined}
                  data-onboarding={item.onboardingAnchor}
                  className={cn(
                    "flex min-h-8 items-center gap-2 rounded-md px-2 py-1.5 text-sm transition-colors outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
                    active
                      ? "bg-primary/15 text-foreground"
                      : "text-subtle-foreground hover:bg-muted/50 hover:text-foreground",
                  )}
                >
                  <Icon aria-hidden className={cn("size-4 shrink-0", active ? "text-primary" : "text-muted-foreground")} />
                  <span className="min-w-0 flex-1">{item.label}</span>
                  {item.badge}
                </Link>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
