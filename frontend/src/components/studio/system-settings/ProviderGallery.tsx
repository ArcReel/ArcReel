import { externalLinkClick } from "@/actions/external-link";
import { ChevronRight, Plus } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "wouter";
import { cn } from "cn";
import { providerSettingsPath, settingsSectionPath } from "@/app-routes";
import { ProviderIcon } from "@/components/shared/model-config/ProviderIcon";
import { useSegmentThumb } from "@/components/ui/segmented-control";
import { buttonVariants } from "@/components/ui/button";
import { ProviderSearch } from "./ProviderSearch";
import { useSectionConfigIssues } from "@/stores/config-status-store";
import type { SponsorPreset } from "@/types";
import { ConfigIssueNotice } from "./ConfigIssueNotice";
import { capabilities } from "./providerModelDisplay";
import type { Plan, Vendor } from "./providerGroups";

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
  plan: Plan;
}

// 赞助商预设没有模型清单，能力筛选不隐藏它；接入后按实际模型参与筛选。
function sponsorCard(sponsor: SponsorPreset): Card {
  const plan: Plan = {
    id: `sponsor-${sponsor.id}`,
    label: sponsor.display_name,
    href: settingsSectionPath("providers", { custom: "new", sponsor: sponsor.id }),
    configured: false,
    media: [],
    models: 0,
    sponsor,
  };
  return { vendor: { id: plan.id, label: sponsor.display_name, icon: sponsor.icon_key, plans: [plan] }, plan };
}

export function ProviderGallery({ vendors, sponsors: offered = [], cap, query, setQuery }: {
  vendors: Vendor[];
  sponsors?: SponsorPreset[];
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
  const named = (...names: (string | undefined)[]) => names.some((name) => name?.toLowerCase().includes(needle));
  for (const vendor of vendors) {
    const matches = vendor.plans.filter((plan) =>
      (!filter || plan.media.includes(filter)) && named(vendor.label, plan.label, plan.id, plan.displayName, plan.sponsor?.display_name));
    const plan = matches.find((p) => p.configured) ?? matches[0];
    if (plan) (plan.configured ? enabled : available).push({ vendor, plan });
  }
  for (const sponsor of offered) {
    if (named(sponsor.display_name, sponsor.id)) sponsors.push(sponsorCard(sponsor));
  }

  return (
    <div className="relative flex min-h-0 flex-1 flex-col items-center gap-6 overflow-y-auto p-4 *:w-full *:max-w-[82rem] sm:p-6 xl:p-8">
      <ConfigIssueNotice issues={issues} />
      <div data-onboarding="provider-toolbar" className="flex flex-wrap items-center gap-2">
        <div ref={group} data-onboarding="provider-filters" className="sg-seg relative flex max-w-full items-center gap-0.5 overflow-x-auto rounded-full bg-accent p-[3px]">
          <span ref={thumb} aria-hidden className="sg-seg-thumb" />
          {filters.map(([id, label, color]) => (
            <Link key={id} replace href={settingsSectionPath("providers", id ? { cap: id } : {})}
              aria-current={filter === id ? "page" : undefined}
              className={cn("sg-press relative flex h-8 shrink-0 max-md:min-h-[40px] max-md:min-w-[40px] max-md:justify-center max-md:px-2 items-center gap-1.5 rounded-full px-3 text-sm font-medium transition-colors",
                filter === id ? "text-primary" : "text-subtle-foreground hover:text-foreground")}>
              {id && <span aria-hidden className={cn("size-1.5 rounded-full", color)} />}{t(label)}
            </Link>
          ))}
        </div>
        <ProviderSearch label={t("provider_search")}
          className="ml-auto max-w-64 min-w-36 flex-1" query={query} setQuery={setQuery} />
        <Link replace data-onboarding="provider-add-custom" className={buttonVariants({ size: "sm", className: "max-md:min-h-[40px]" })} href={providerSettingsPath({ newCustom: {} })}>
          <Plus aria-hidden />{t("add_custom_provider")}
        </Link>
      </div>
      {[
        { title: "pm_filter_enabled", items: enabled },
        { title: "provider_sponsors", items: sponsors },
        { title: "provider_available", items: available },
      ].map(({ title, items }) => items.length > 0 && (
        <section
          key={title}
          data-onboarding={title === "provider_available" || (title === "pm_filter_enabled" && available.length === 0) ? "provider-gallery" : undefined}
          className="flex flex-col gap-3"
        >
          <div className="flex items-center gap-2">
            <h2 className="text-base font-semibold">{t(title)}</h2>
            {items === sponsors
              ? <a href={BECOME_SPONSOR_URL} className="ml-auto text-xs text-muted-foreground hover:text-primary max-md:inline-flex max-md:min-h-[40px] max-md:items-center">{t("provider_become_sponsor")} ↗</a>
              : <span className="text-xs text-muted-foreground tabular-nums">{items.length}</span>}
          </div>
          <div className="grid gap-3 @xl/page:grid-cols-2 @4xl/page:grid-cols-3">
            {items.map(({ vendor, plan }) => (
              <ProviderCard key={plan.id} vendor={vendor} plan={plan} filter={filter} />
            ))}
          </div>
        </section>
      ))}
      {!enabled.length && !sponsors.length && !available.length &&
        <p role="status" className="text-sm text-muted-foreground">{t("provider_no_match")}</p>}
    </div>
  );
}

function ProviderCard({ vendor, plan, filter }: Card & { filter: string }) {
  const { t } = useTranslation("dashboard");
  const { configured, sponsor } = plan;
  const label = sponsor ? plan.label : vendor.label;
  const icon = sponsor ? sponsor.icon_key : vendor.icon;
  const detail = sponsor
    ? sponsor.benefit || sponsor.tagline
    : vendor.plans.length > 1
      ? configured ? plan.label : t("provider_plan_count", { count: vendor.plans.length })
      : configured && t("provider_model_count", { count: plan.models });
  return (
    <div className={cn("sg-card-interactive surface-raised relative flex min-w-0 items-center gap-3 p-4 ring-1",
      sponsor ? "ring-primary/30" : "ring-border/60")}>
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
          <Capabilities media={sponsor ? plan.media : vendor.plans.flatMap((p) => p.media)} />
          <span className="truncate" title={detail || undefined}>{detail}</span>
        </div>
      </div>
      {sponsor?.url ? (
        <a href={sponsor.url} onClick={externalLinkClick("provider_site")} target="_blank" rel="noopener noreferrer"
          className="relative z-10 shrink-0 rounded-full max-md:inline-flex max-md:min-h-[40px] max-md:items-center px-1.5 py-1 text-xs text-muted-foreground hover:bg-muted hover:text-primary">
          {t("provider_website")} ↗
        </a>
      ) : <ChevronRight aria-hidden className="size-4 shrink-0 text-muted-foreground opacity-0 transition-opacity" />}
    </div>
  );
}
