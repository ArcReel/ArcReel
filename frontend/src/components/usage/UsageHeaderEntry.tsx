import { useEffect } from "react";
import { Activity } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Popover, PopoverTrigger } from "@/components/ui/popover";
import { useAppStore } from "@/stores/app-store";
import { useTasksStore } from "@/stores/tasks-store";
import { useUsageHeaderStore } from "@/stores/usage-header-store";
import { usageCostParts } from "./usage-cost";
import { UsagePopover } from "./UsagePopover";

export function UsageHeaderEntry({ projectName }: { projectName: string }) {
  const { t } = useTranslation("dashboard");

  const open = useAppStore((s) => s.usagePanelOpen);
  const setOpen = useAppStore((s) => s.setUsagePanelOpen);
  const summary = useUsageHeaderStore((s) => s.summary);
  const refresh = useUsageHeaderStore((s) => s.refresh);
  const running = useTasksStore((s) => s.stats.running);
  const queued = useTasksStore((s) => s.stats.queued);
  const activeCount = running + queued;

  useEffect(() => {
    if (open) void refresh();
  }, [open, refresh]);

  const cost = summary && usageCostParts(summary.kpi, summary.primary_currency);
  const primaryText = cost?.main ?? (cost?.unpriced ? t("usage_cost_unpriced") : cost?.subscription ? t("usage_cost_subscription_included") : "—");
  const others = cost?.others ?? [];
  const fullCost = [primaryText, ...others].join(" + ");
  const label =
    activeCount > 0
      ? t("usage_entry_aria_active", { cost: fullCost, count: activeCount })
      : t("usage_entry_aria", { cost: fullCost });

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        render={
          <Button variant="outline" size="sm" aria-label={label} className="relative" />
        }
      >
        <Activity
          aria-hidden="true"
          data-icon="inline-start"
          className={activeCount > 0 ? "animate-breath text-primary" : "text-muted-foreground"}
        />
        <span className="num">{primaryText}</span>
        {others.map((amount) => (
          <span key={amount} className="num text-xs font-normal text-muted-foreground">
            {" "}{amount}
          </span>
        ))}
        {activeCount > 0 && (
          <span
            aria-hidden="true"
            className="absolute -top-1.5 -right-1.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-primary px-1 text-xs font-medium text-primary-foreground"
          >
            {" "}{activeCount > 9 ? "9+" : activeCount}
          </span>
        )}
      </PopoverTrigger>
      <UsagePopover projectName={projectName} />
    </Popover>
  );
}
