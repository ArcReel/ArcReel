import { AlertTriangle } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "wouter";
import { cn } from "cn";

import { settingsSectionPath, type SettingsSection } from "@/app-routes";
import { ConfigIssueNotice } from "./ConfigIssueNotice";
import { SettingsBody, type ContainerTier } from "@/components/studio/system-settings/SettingsBody";
import { useSectionConfigIssues } from "@/stores/config-status-store";

export interface SubnavItem {
  section: SettingsSection;
  label: string;
  tier: ContainerTier;
  /** 归入「高级」分组，排在常用分区之后。 */
  advanced?: boolean;
}

/**
 * 设置页内的分区切换：每个分区是一个地址（section），切换走路由，未保存修改照常拦截。
 * 全出血分区自己管理滚动，配置问题提示放在分区顶部。
 */
export function SubnavPage({
  label,
  items,
  active,
  children,
}: {
  label: string;
  items: SubnavItem[];
  active: SettingsSection;
  children: React.ReactNode;
}) {
  const { t } = useTranslation("dashboard");
  const current = items.find((item) => item.section === active) ?? items[0];
  const allIssues = useSectionConfigIssues();
  const activeIssues = allIssues.filter((issue) => issue.section === current.section);
  const flagged = new Set(allIssues.map((issue) => issue.section));
  const firstAdvanced = items.findIndex((item) => item.advanced);

  return (
    <>
      <nav aria-label={label} className="relative flex shrink-0 items-center gap-1 overflow-x-auto border-b px-3 py-2">
        {items.map((item, index) => {
          const selected = item.section === current.section;
          return (
            <span key={item.section} className="flex shrink-0 items-center gap-1">
              {index === firstAdvanced && (
                <span className="ml-2 border-l border-border pl-3 text-xs text-muted-foreground">
                  {t("settings_subnav_advanced")}
                </span>
              )}
              <Link
                href={settingsSectionPath(item.section)}
                onClick={selected ? (event) => event.preventDefault() : undefined}
                replace
                aria-current={selected ? "page" : undefined}
                className={cn(
                  "flex h-8 items-center gap-1.5 rounded-full px-3 text-sm whitespace-nowrap transition-colors outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
                  selected ? "bg-primary/12 font-medium text-primary" : "text-subtle-foreground hover:bg-muted hover:text-foreground",
                )}
              >
                {item.label}
                {flagged.has(item.section) && (
                  <span role="img" aria-label={t("config_incomplete")} className="text-warn">
                    <AlertTriangle aria-hidden className="size-3.5" />
                  </span>
                )}
              </Link>
            </span>
          );
        })}
      </nav>
      {current.tier === "bleed" && activeIssues.length > 0 && (
        <div className="shrink-0 px-6 pt-4">
          <ConfigIssueNotice issues={activeIssues} />
        </div>
      )}
      <SettingsBody key={current.section} tier={current.tier}>{children}</SettingsBody>
    </>
  );
}
