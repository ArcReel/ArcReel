import { Fragment } from "react";
import { AlertTriangle } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "wouter";
import { cn } from "cn";

import { settingsSectionPath, type SettingsSection } from "@/app-routes";
import { useRevealSettingsLink } from "./useRevealSettingsLink";
import { ConfigIssueNotice } from "./ConfigIssueNotice";
import { SettingsBody, type ContainerTier } from "@/components/studio/system-settings/SettingsBody";
import { useSegmentThumb } from "@/components/ui/segmented-control";
import { useSectionConfigIssues } from "@/stores/config-status-store";

export interface SubnavItem {
  section: SettingsSection;
  label: string;
  tier: ContainerTier;
  /** 归入「高级」分组，排在常用分区之后。 */
  advanced?: boolean;
  infoBadgeCount?: number;
}

/**
 * 设置页内的分区切换：每个分区是一个地址（section），切换走路由，未保存修改照常拦截。
 * 全出血分区自己管理滚动，配置问题提示放在分区顶部。
 */
export function SubnavPage({
  label,
  items,
  active,
  onPrefetch,
  children,
}: {
  label: string;
  items: SubnavItem[];
  active: SettingsSection;
  onPrefetch?: (section: SettingsSection) => void;
  children: React.ReactNode;
}) {
  const { t } = useTranslation("dashboard");
  const current = items.find((item) => item.section === active) ?? items[0];
  const { group, thumb } = useSegmentThumb<HTMLElement>(current.section, items.length);
  const reveal = useRevealSettingsLink();
  const allIssues = useSectionConfigIssues();
  const activeIssues = allIssues.filter((issue) => issue.section === current.section);
  const flagged = new Set(allIssues.map((issue) => issue.section));
  const firstAdvanced = items.findIndex((item) => item.advanced);

  return (
    <>
      <div className="min-w-0 shrink-0 overflow-x-auto border-b px-4 py-2 max-md:snap-x sg-settings-strip max-md:[scrollbar-width:none] sm:px-6 md:px-3">
        <nav ref={group} aria-label={label} className="sg-seg relative inline-flex items-center gap-0.5 rounded-full bg-accent p-[3px]">
          <span ref={thumb} aria-hidden className="sg-seg-thumb" />
          {items.map((item, index) => {
            const selected = item.section === current.section;
            return (
              <Fragment key={item.section}>
                {index === firstAdvanced && (
                  <span aria-hidden className="mx-1 h-4 border-l border-border/80" />
                )}
                <Link
                  ref={selected ? reveal : undefined}
                  href={settingsSectionPath(item.section)}
                  onPointerEnter={onPrefetch ? () => onPrefetch(item.section) : undefined}
                  onFocus={onPrefetch ? () => onPrefetch(item.section) : undefined}
                  onClick={selected ? (event) => event.preventDefault() : undefined}
                  replace
                  aria-current={selected ? "page" : undefined}
                  className={cn(
                    "sg-press relative flex h-8 shrink-0 max-md:min-h-[40px] max-md:snap-center items-center gap-1.5 rounded-full px-3 text-sm whitespace-nowrap transition-colors outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
                    selected ? "font-medium text-foreground" : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  {item.label}
                  {flagged.has(item.section) ? (
                    <span role="img" aria-label={t("config_incomplete")} className="text-warn">
                      <AlertTriangle aria-hidden className="size-3.5" />
                    </span>
                  ) : (item.infoBadgeCount ?? 0) > 0 && (
                    <span role="img" aria-label={t("agent_cli_updates_available", { count: item.infoBadgeCount })}
                      className="size-2 rounded-full bg-primary" />
                  )}
                </Link>
              </Fragment>
            );
          })}
        </nav>
      </div>
      {current.tier === "bleed" && current.section !== "providers" && activeIssues.length > 0 && (
        <div className="shrink-0 px-4 pt-4 sm:px-6">
          <ConfigIssueNotice issues={activeIssues} />
        </div>
      )}
      <SettingsBody key={current.section} tier={current.tier}>{children}</SettingsBody>
    </>
  );
}
