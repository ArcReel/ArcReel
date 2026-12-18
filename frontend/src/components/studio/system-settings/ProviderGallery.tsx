import { ChevronRight, Plus } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "wouter";
import { cn } from "cn";
import { providerSettingsPath, settingsSectionPath } from "@/app-routes";
import { ProviderIcon } from "@/components/shared/model-config/ProviderIcon";
import { useSegmentThumb } from "@/components/ui/segmented-control";
import { buttonVariants } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useSectionConfigIssues } from "@/stores/config-status-store";
import { ConfigIssueNotice } from "./ConfigIssueNotice";
import { capabilities } from "./providerModelDisplay";
import type { Vendor } from "./providerGroups";

function Capabilities({ media }: { media: string[] }) {
  const { t } = useTranslation("dashboard");
  return <span className="flex shrink-0 items-center gap-1.5">
    {capabilities.map(([id, label, color]) => media.includes(id) && (
      <span key={id} title={t(label)} className={cn("size-1.5 rounded-full", color)}>
        <span className="sr-only">{t(label)}</span>
      </span>
    ))}
  </span>;
}

const BECOME_SPONSOR_URL = "mailto:support@arc-reel.com";
const filters = [["", "all", ""], ...capabilities];

interface Card {
  vendor: Vendor;
  plan: Vendor["plans"][number];
}

export function ProviderGallery({ vendors, cap, query, setQuery }: {
  vendors: Vendor[];
  cap: string | null;
  query: string;
  setQuery: (value: string) => void;
}) {
  const { t } = useTranslation("dashboard");
  const issues = useSectionConfigIssues("providers");
  const filter = capabilities.find(([id]) => id === cap)?.[0] ?? "";
  const { group, thumb } = useSegmentThumb<HTMLDivElement>(filter, filters.length);
  const needle = query.trim().toLowerCase();
  const enabled: Card[] = [];
  const sponsors: Card[] = [];
  const available: Card[] = [];
  for (const vendor of vendors) {
    const matches = vendor.plans.filter((plan) =>
      (!filter || plan.media.includes(filter)) &&
      [vendor.label, plan.label, plan.id, plan.displayName].some((name) => name?.toLowerCase().includes(needle)));
    for (const plan of matches) {
      if (plan.sponsor) (plan.configured ? enabled : sponsors).push({ vendor, plan });
    }
    if (matches.some((plan) => plan.configured && plan.sponsor)) continue;
    const plan = matches.find((p) => p.configured) ?? matches.find((p) => !p.sponsor);
    if (plan) (plan.configured ? enabled : available).push({ vendor, plan });
  }
  sponsors.sort((a, b) => a.plan.sponsor!.order - b.plan.sponsor!.order);

  return (
    <div className="relative flex min-h-0 flex-1 flex-col items-center gap-6 overflow-y-auto p-4 *:w-full *:max-w-[82rem] sm:p-6 xl:p-8">
      <ConfigIssueNotice issues={issues} />
      <div className="flex flex-wrap items-center gap-2">
        <div ref={group} className="sg-seg relative flex max-w-full items-center gap-0.5 overflow-x-auto rounded-full bg-accent p-[3px]">
          <span ref={thumb} aria-hidden className="sg-seg-thumb" />
          {filters.map(([id, label, color]) => (
            <Link key={id} replace href={settingsSectionPath("providers", id ? { cap: id } : {})}
              aria-current={filter === id ? "page" : undefined}
              className={cn("sg-press relative flex h-8 shrink-0 items-center gap-1.5 rounded-full px-3 text-sm font-medium transition-colors",
                filter === id ? "text-primary" : "text-subtle-foreground hover:text-foreground")}>
              {id && <span aria-hidden className={cn("size-1.5 rounded-full", color)} />}{t(label)}
            </Link>
          ))}
        </div>
        <Input type="search" aria-label={t("provider_search")} placeholder={t("provider_search")}
          className="ml-auto max-w-64 min-w-36 flex-1" value={query} onChange={(e) => setQuery(e.target.value)} />
        <Link replace className={buttonVariants({ size: "sm" })} href={providerSettingsPath({ newCustom: {} })}>
          <Plus aria-hidden />{t("add_custom_provider")}
        </Link>
      </div>
      {[
        { title: "pm_filter_enabled", items: enabled },
        { title: "provider_sponsors", items: sponsors },
        { title: "provider_available", items: available },
      ].map(({ title, items }) => items.length > 0 && (
        <section key={title} className="flex flex-col gap-3">
          <div className="flex items-center gap-2">
            <h2 className="text-base font-semibold">{t(title)}</h2>
            {items === sponsors
              ? <a href={BECOME_SPONSOR_URL} className="ml-auto text-xs text-muted-foreground hover:text-primary">{t("provider_become_sponsor")} ↗</a>
              : <span className="text-xs text-muted-foreground tabular-nums">{items.length}</span>}
          </div>
          <div className={cn("grid gap-3", items === sponsors ? "@xl/page:grid-cols-2" : "@xl/page:grid-cols-2 @4xl/page:grid-cols-3")}>
            {items.map(({ vendor, plan }) => (
              items === sponsors
                ? <SponsorCard key={plan.id} vendor={vendor} plan={plan} filter={filter} />
                : <ProviderCard key={plan.id} vendor={vendor} plan={plan} filter={filter} />
            ))}
          </div>
        </section>
      ))}
      {!enabled.length && !sponsors.length && !available.length &&
        <p role="status" className="text-sm text-muted-foreground">{t("provider_no_match")}</p>}
    </div>
  );
}

function SponsorCard({ plan, filter }: Card & { filter: string }) {
  const { t } = useTranslation("dashboard");
  const { sponsor, configured } = plan;
  const label = plan.displayName ?? plan.label;
  const href = filter ? plan.href + "&cap=" + filter : plan.href;
  const summary = plan.description || sponsor?.tagline;
  return (
    <div className="sg-card-interactive surface-raised relative flex min-w-0 flex-col gap-3 rounded-2xl p-4 ring-1 ring-primary/25">
      <div className="flex min-w-0 items-center gap-3">
        <div className="grid size-10 shrink-0 place-items-center rounded-xl bg-background/75 ring-1 ring-border/50">
          <ProviderIcon providerId={plan.id} className="size-6" />
        </div>
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <div className="flex min-w-0 items-center gap-2">
            <Link replace href={href} className="flex min-w-0 items-center gap-2 text-sm font-semibold after:absolute after:inset-0">
              <span className="truncate" title={label}>{label}</span>
              {configured && <span className="size-1.5 shrink-0 rounded-full bg-good" />}
            </Link>
          </div>
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <Capabilities media={plan.media} />
          </div>
        </div>
        {sponsor?.url && (
          <a
            href={sponsor.url}
            target="_blank"
            rel="noopener noreferrer"
            className="relative z-10 shrink-0 rounded-full border border-border/60 bg-background/70 px-2.5 py-1 text-xs font-medium text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary"
          >
            {t("provider_website")} ↗
          </a>
        )}
      </div>
      {summary && (
        <p className="text-xs leading-relaxed text-muted-foreground text-pretty">
          {summary}
        </p>
      )}
    </div>
  );
}

function ProviderCard({ vendor, plan, filter }: Card & { filter: string }) {
  const { t } = useTranslation("dashboard");
  const { configured } = plan;
  const label = vendor.label;
  const icon = vendor.icon;
  const detail = vendor.plans.length > 1
    ? configured ? plan.label : t("provider_plan_count", { count: vendor.plans.length })
    : configured && t("provider_model_count", { count: plan.models });
  return (
    <div className="sg-card-interactive surface-raised relative flex min-w-0 items-center gap-3 p-4 ring-1 ring-border/60">
      {icon ? <ProviderIcon providerId={icon} className="size-7 shrink-0" />
        : <span aria-hidden className="grid size-7 shrink-0 place-items-center rounded-lg bg-muted">{vendor.initial}</span>}
      <div className="flex min-w-0 flex-1 flex-col gap-1.5">
        <div className="flex h-5 items-center gap-2">
          <Link replace href={filter ? plan.href + "&cap=" + filter : plan.href}
            className="flex min-w-0 items-center gap-2 text-sm font-medium after:absolute after:inset-0">
            <span className="truncate" title={label}>{label}</span>
            {configured && <span className="size-1.5 shrink-0 rounded-full bg-good" />}
          </Link>
        </div>
        <div className="flex min-h-4 items-center gap-2 text-xs text-muted-foreground">
          <Capabilities media={vendor.plans.flatMap((p) => p.media)} />
          <span className="truncate" title={detail || undefined}>{detail}</span>
        </div>
      </div>
      <ChevronRight aria-hidden className="size-4 shrink-0 text-muted-foreground opacity-0 transition-opacity" />
    </div>
  );
}
