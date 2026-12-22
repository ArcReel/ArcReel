import { FileRowsSkeleton } from "../../shared/StudioSkeleton";
import { ExternalLink } from "lucide-react";
import { Link } from "wouter";
import { useTranslation } from "react-i18next";
import { settingsSectionPath, endpointSettingsPath, marketSettingsPath } from "@/app-routes";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { buttonVariants } from "@/components/ui/button";
import type { MarketSubmission } from "@/types";
import { MARKET_CONTRIBUTING_URL } from "./market-links";
import { MarketSubmissionBadge } from "./MarketSubmissionBadge";

export function MarketSharedTab({
  officialEnabled,
  submissions,
  failed,
}: {
  officialEnabled: boolean | undefined;
  failed: boolean;
  submissions: MarketSubmission[] | null;
}) {
  const { t } = useTranslation("dashboard");

  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-6">
      {officialEnabled === false ? (
        <div className="flex flex-col items-start gap-3 rounded-lg border border-dashed border-border px-4 py-6 text-sm text-muted-foreground">
          <p>{t("market_shared_requires_official")}</p>
          <Link href={marketSettingsPath("settings")} className={buttonVariants({ variant: "outline", size: "sm" })}>
            {t("market_open_settings")}
          </Link>
        </div>
      ) : submissions === null ? (
        failed ? <p role="alert" className="text-sm text-muted-foreground">{t("common:load_failed")}</p> : <FileRowsSkeleton />
      ) : submissions.length === 0 ? (
        <p className="rounded-lg border border-dashed border-border px-4 py-6 text-sm text-muted-foreground">
          {t("market_shared_empty")}
        </p>
      ) : (
        <ul className="flex flex-col divide-y divide-border surface-raised ring-1 ring-border/60 overflow-hidden">
          {submissions.map((submission) => {
            const href = submission.endpoint_key ? endpointSettingsPath(submission.endpoint_key)
              : submission.entry_type === "skill" && submission.scope === "global" ? settingsSectionPath("agent-skills") : null;
            const title = submission.endpoint_display_name || submission.title || submission.slug;
            return (
              <li key={`${submission.pr_url}/${submission.project_name ?? submission.endpoint_id}`} className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
                <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                  {href ? <Link href={href} className="truncate text-sm font-medium hover:underline">{title}</Link>
                    : <a href={submission.pr_url} target="_blank" rel="noreferrer" className="truncate text-sm font-medium hover:underline">{title}</a>}
                  <span className="text-xs text-muted-foreground">
                    {t(submission.entry_type === "skill" ? "market_skills" : "market_endpoints")} {submission.project_name}
                  </span>
                  <TruncatedText text={submission.slug} className="font-mono text-xs text-muted-foreground" />
                </div>
                <MarketSubmissionBadge submission={submission} />
              </li>
            );
          })}
        </ul>
      )}

      <div className="flex flex-col items-start gap-2 text-sm text-muted-foreground">
        <p>{t("market_contribute_body")}</p>
        <a
          href={MARKET_CONTRIBUTING_URL}
          target="_blank"
          rel="noreferrer"
          className="inline-flex items-center gap-1 text-primary underline-offset-4 hover:underline"
        >
          {t("market_contribute_link")}
          <ExternalLink className="size-3.5" aria-hidden />
        </a>
      </div>
    </div>
  );
}
