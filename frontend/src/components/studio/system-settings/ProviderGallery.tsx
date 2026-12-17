import { Plus, Workflow } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "wouter";
import { cn } from "cn";
import { providerSettingsPath, settingsSectionPath } from "@/app-routes";
import { ProviderIcon } from "@/components/shared/model-config/ProviderIcon";
import { Badge } from "@/components/ui/badge";
import { buttonVariants } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { ProviderInfo } from "@/types";
import type { Vendor } from "./providerGroups";

const capabilities = [
  ["video", "media_type_video", "bg-primary"],
  ["image", "tool_summary_media_type_image", "bg-good"],
  ["text", "media_type_text", "bg-warn"],
  ["audio", "endpoint_audio_group", "bg-destructive"],
];

function Capabilities({ media }: { media: string[] }) {
  const { t } = useTranslation("dashboard");
  return <span className="flex items-center gap-1.5">
    {capabilities.map(([id, label, color]) => media.includes(id) && (
      <span key={id} title={t(label)} className={cn("size-1.5 rounded-full", color)}>
        <span className="sr-only">{t(label)}</span>
      </span>
    ))}
  </span>;
}

const grid = "grid gap-3 @xl/page:grid-cols-2 @4xl/page:grid-cols-3";
const card = "surface-raised flex min-w-0 items-center gap-3 p-4 ring-1 ring-border/60";

export function ProviderGallery({ vendors, providers, cap, query, setQuery }: {
  vendors: Vendor[];
  providers: ProviderInfo[];
  cap: string | null;
  query: string;
  setQuery: (value: string) => void;
}) {
  const { t } = useTranslation("dashboard");
  const sponsors = providers.filter((p) => p.sponsor).sort((a, b) => a.sponsor!.order - b.sponsor!.order);
  const filter = capabilities.find(([id]) => id === cap)?.[0];
  const drill = (href: string) => filter ? href + "&cap=" + filter : href;
  const needle = query.trim().toLowerCase();
  const cards = vendors.flatMap((vendor) => {
    const matches = vendor.plans.filter((plan) =>
      (!filter || plan.media.includes(filter)) &&
      [vendor.label, plan.label, plan.id].some((name) => name.toLowerCase().includes(needle)));
    const plan = matches.find((p) => p.configured) ?? matches[0];
    if (!plan || (!plan.configured && plan.sponsor && !needle && !filter)) return [];
    return [{ vendor, plan }];
  });

  return (
    <div className="relative flex min-h-0 flex-1 flex-col gap-6 overflow-y-auto p-4 sm:p-6 xl:p-8">
      {sponsors.length > 0 && (
        <section className="flex flex-col gap-3">
          <h2 className="text-base font-semibold">{t("provider_sponsors")}</h2>
          <div className={sponsors.length > 1 ? grid : undefined}>
            {sponsors.map(({ id, sponsor, media_types, display_name, status }) => sponsor && (
              <div key={id} className={cn(card, "flex-wrap")}>
                <ProviderIcon providerId={id} className="size-7 shrink-0" />
                <div className="min-w-0 flex-1 basis-40">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">{display_name}</span>
                    <Badge variant="outline">{t("provider_sponsor")}</Badge>
                    <Capabilities media={media_types} />
                  </div>
                  <p className="mt-1 text-sm text-muted-foreground">{sponsor.tagline}</p>
                </div>
                <div className="flex flex-wrap items-center gap-3">
                  <a href={sponsor.url} target="_blank" rel="noopener noreferrer" className="text-sm text-primary hover:underline">
                    {t("provider_get_key")} ↗
                  </a>
                  <Link replace className={buttonVariants({ variant: "outline", size: "sm" })} href={drill(providerSettingsPath({ preset: id }))}>
                    {t(status === "ready" ? "pm_filter_enabled" : "provider_configure")}
                  </Link>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex flex-wrap items-center gap-1">
          {[["", "all", ""], ...capabilities].map(([id, label, color]) => (
            <Link key={id} replace href={settingsSectionPath("providers", id ? { cap: id } : {})}
              aria-current={(filter ?? "") === id ? "page" : undefined}
              className={cn("flex h-8 items-center gap-1.5 rounded-full px-3 text-sm",
                (filter ?? "") === id ? "bg-primary/12 text-primary" : "text-subtle-foreground hover:bg-muted")}>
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
      {[true, false].map((enabled) => {
        const items = cards.filter(({ plan }) => plan.configured === enabled);
        return items.length > 0 && (
          <section key={String(enabled)} className="flex flex-col gap-3">
            <h2 className="text-base font-semibold">{t(enabled ? "pm_filter_enabled" : "provider_available")}</h2>
            <div className={grid}>
              {items.map(({ vendor, plan }) => (
                <Link key={vendor.id} replace href={drill(plan.href)}
                  className={cn(card, "transition-colors hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring")}>
                  {vendor.icon ? <ProviderIcon providerId={vendor.icon} className="size-7 shrink-0" />
                    : vendor.id === "comfyui" ? <Workflow className="size-6 shrink-0" aria-hidden />
                    : <span aria-hidden className="grid size-7 shrink-0 place-items-center rounded-lg bg-muted">{vendor.initial}</span>}
                  <div className="flex min-w-0 flex-1 flex-col gap-1.5">
                    <div className="flex items-center gap-2">
                      <span className="truncate text-sm font-medium" title={vendor.label}>{vendor.label}</span>
                      {enabled && <span className="size-1.5 shrink-0 rounded-full bg-good" />}
                    </div>
                    <div className="flex items-center gap-2 text-xs text-muted-foreground">
                      <Capabilities media={vendor.plans.flatMap((p) => p.media)} />
                      <span className="truncate">{vendor.plans.length > 1
                        ? enabled ? plan.label : t("provider_plan_count", { count: vendor.plans.length })
                        : enabled && t("provider_model_count", { count: plan.models })}</span>
                    </div>
                  </div>
                </Link>
              ))}
            </div>
          </section>
        );
      })}
      {!cards.length && <p role="status" className="text-sm text-muted-foreground">{t("provider_no_match")}</p>}
    </div>
  );
}
