import { AlertTriangle } from "lucide-react";
import { useId } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "wouter";
import { cn } from "cn";
import { settingsSectionPath } from "@/app-routes";
import type { ConfigIssue } from "@/stores/config-status-store";
import { capabilities } from "./providerModelDisplay";

export function ConfigIssueNotice({ issues }: { issues: ConfigIssue[] }) {
  const { t } = useTranslation("dashboard");
  const titleId = useId();
  if (issues.length === 0) return null;

  const missing = issues.map(({ key }) =>
    capabilities.find(([cap]) => cap !== "audio" && key === `no-${cap}-provider`));
  const providersOnly = missing.every(Boolean);
  const only = !providersOnly && issues.length === 1 ? issues[0] : undefined;
  return (
    <div role="note" aria-labelledby={titleId}
      className="flex flex-wrap items-center gap-x-2.5 gap-y-1.5 rounded-xl bg-warn/8 px-3.5 py-2.5 text-sm ring-1 ring-warn/20">
      <AlertTriangle aria-hidden className="size-4 shrink-0 text-warn" />
      <span id={titleId} className="font-medium text-foreground">{t(only?.label ?? "config_incomplete")}</span>
      {only ? (
        only.description && <span className="text-xs text-muted-foreground">{t(only.description)}</span>
      ) : issues.map((issue, index) => {
        const capability = providersOnly && missing[index];
        const label = t(issue.label);
        if (!capability) return (
          <span key={issue.key} className="inline-flex items-center rounded-full bg-background/80 px-2.5 py-0.5 text-xs text-muted-foreground ring-1 ring-warn/20">
            {label}
          </span>
        );
        const [cap, labelKey, dot] = capability;
        return (
          <Link key={issue.key} replace href={settingsSectionPath("providers", { cap })} title={label} aria-label={label}
            className="sg-press inline-flex items-center max-md:relative max-md:my-2.5 max-md:min-w-[40px] max-md:after:absolute max-md:after:inset-x-0 max-md:after:top-1/2 max-md:after:h-[40px] max-md:after:-translate-y-1/2 gap-1.5 rounded-full bg-background/85 px-2.5 py-0.5 text-xs font-medium text-foreground ring-1 ring-warn/25 transition-colors hover:bg-background hover:ring-warn/50">
            <span aria-hidden className={cn("size-1.5 rounded-full", dot)} />{t(labelKey)}
          </Link>
        );
      })}
    </div>
  );
}
