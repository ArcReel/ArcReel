import { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useSearch } from "wouter";
import { Loader2, Plus, Workflow } from "lucide-react";
import { useTranslation } from "react-i18next";
import { providerSettingsPath } from "@/app-routes";
import { useProviderCatalog } from "@/hooks/useProviderCatalog";
import { useAppStore } from "@/stores/app-store";
import { ProviderIcon } from "@/components/shared/model-config/ProviderIcon";
import { SecondaryRailList } from "@/components/shared/master-detail/SecondaryRail";
import { Button, buttonVariants } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ProviderDetail } from "./ProviderDetail";
import { CustomProviderDetail } from "./settings/CustomProviderDetail";
import { CustomProviderForm } from "./settings/CustomProviderForm";
import { providerGroups, type Vendor } from "./settings/providerGroups";

function VendorList({ vendors, label, active, needle }: {
  vendors: Vendor[];
  label: string;
  active?: string;
  needle: string;
}) {
  const { t } = useTranslation("dashboard");
  if (!vendors.length) return null;
  const items = vendors.map((vendor) => {
    const { id, plans } = vendor;
    const match = needle && !vendor.label.toLowerCase().includes(needle)
      ? plans.find((item) => item.label.toLowerCase().includes(needle))
      : undefined;
    const plan = match ?? plans.find((item) => item.id === active) ?? plans.find((item) => item.configured) ?? plans[0];
    return {
      id,
      label: vendor.label,
      description: plans.length > 1 ? plan.label : t(plan.configured ? "status_ready" : "status_unconfigured"),
      href: plan.href,
      icon: vendor.icon ? (
        <ProviderIcon providerId={vendor.icon} className="size-5" />
      ) : id === "comfyui" ? (
        <Workflow className="size-5" />
      ) : (
        <span className="inline-flex size-5 items-center justify-center rounded-md bg-muted text-xs">
          {vendor.initial}
        </span>
      ),
    };
  });
  return (
    <div className="flex flex-col gap-1">
      <h3 className="px-2.5 text-xs font-medium text-muted-foreground">{label}</h3>
      <SecondaryRailList group={{ id: label, label, items }} activeId={vendors.find((v) => v.plans.some((p) => p.id === active))?.id ?? null} replace />
    </div>
  );
}

export function ProviderSection() {
  const { t, i18n } = useTranslation(["dashboard", "common"]);
  const { providers, customProviders, loading, error, reload, refresh } = useProviderCatalog(i18n.language);
  const [autoVerifyCustomId, setAutoVerifyCustomId] = useState<number | null>(null);
  const [query, setQuery] = useState("");
  const [, navigate] = useLocation();
  const search = useSearch();
  const params = new URLSearchParams(search);
  const preset = params.get("provider");
  const custom = params.get("custom");
  const creating = custom === "new";
  const comfy = creating && preset === "comfyui";
  const active = creating ? (comfy ? "comfyui-new" : "new") : custom ? `custom-${custom}` : preset ?? "";
  const model = params.get("model") ?? undefined;
  const endpoint = params.get("endpoint") ?? undefined;
  const baseUrl = params.get("base_url") ?? undefined;
  const groups = useMemo(
    () => providerGroups(providers, customProviders, t("provider_new_plan")),
    [providers, customProviders, t],
  );
  const vendor = [...groups.builtin, ...groups.connections].find((v) => v.plans.some((p) => p.id === active));
  const first = groups.builtin[0]?.plans[0].href;
  const selectFirst = useCallback(() => {
    if (first) navigate(first, { replace: true });
  }, [first, navigate]);
  // 列表首次显示前就补齐默认方案，避免延后的跳转覆盖用户刚选的分区或方案。
  useLayoutEffect(() => {
    if (!loading && !active) selectFirst();
  }, [loading, active, selectFirst]);

  const currentSearch = useRef<string | null>(null);
  useLayoutEffect(() => {
    currentSearch.current = search;
    return () => { currentSearch.current = null; };
  }, [search]);

  const pushToast = useAppStore((s) => s.pushToast);
  const refreshAfterSave = useCallback(() => {
    if (currentSearch.current === null) return;
    void refresh().then((result) => {
      if (result.status === "failed") pushToast(t("provider_saved_refresh_failed"), "warning");
    });
  }, [refresh, pushToast, t]);

  if (error) {
    return (
      <div role="alert" className="flex flex-col items-start gap-3 p-6">
        <p className="text-sm font-medium text-warn">{t("common:load_failed")}</p>
        <p className="text-sm text-subtle-foreground">{error}</p>
        <Button variant="outline" size="sm" onClick={reload}>{t("common:retry")}</Button>
      </div>
    );
  }
  if (loading) {
    return (
      <div className="flex items-center gap-2 p-6 text-sm text-muted-foreground">
        <Loader2 aria-hidden className="size-4 animate-spin text-primary" />
        {t("loading_providers")}
      </div>
    );
  }

  const needle = query.trim().toLowerCase();
  const matches = (v: Vendor) =>
    [v.label, ...v.plans.map((p) => p.label)].some((name) => name.toLowerCase().includes(needle));
  const builtin = groups.builtin.filter(matches);
  const connections = groups.connections.filter(matches);
  const showPlans = vendor && vendor.plans.length > 1;
  const detail = creating ? (
    <CustomProviderForm
      key={JSON.stringify([active, endpoint, baseUrl])}
      initialBaseUrl={baseUrl}
      initialEndpoint={endpoint}
      comfyui={comfy}
      onSaved={(created) => {
        if (created && currentSearch.current === search) {
          setAutoVerifyCustomId(created.id);
          setQuery("");
          navigate(providerSettingsPath({ custom: created.id }), { replace: true });
        }
        refreshAfterSave();
      }}
    />
  ) : custom && /^[1-9]\d*$/.test(custom) ? (
    <CustomProviderDetail
      key={JSON.stringify([active, model])}
      providerId={Number(custom)}
      initialModelId={model}
      autoVerify={autoVerifyCustomId === Number(custom)}
      onAutoVerifyConsumed={() => setAutoVerifyCustomId(null)}
      onDeleted={() => {
        refreshAfterSave();
        if (currentSearch.current === search) selectFirst();
      }}
      onSaved={refreshAfterSave}
    />
  ) : preset ? (
    <ProviderDetail
      key={JSON.stringify([active, model])}
      providerId={preset}
      initialModelId={model}
      onSaved={refreshAfterSave}
    />
  ) : <p className="p-6 text-sm text-muted-foreground">{t("select_provider")}</p>;

  return (
    <div className="flex min-h-0 min-w-0 flex-1">
      <nav aria-label={t("provider_list")} className="flex w-44 shrink-0 @3xl/page:w-56 flex-col border-r border-border bg-muted/20 @5xl/page:w-68">
        <div className="p-3">
          <Input type="search" aria-label={t("provider_search")} placeholder={t("provider_search")}
            value={query} onChange={(e) => setQuery(e.target.value)} />
        </div>
        <div className="relative flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto px-2 pb-4">
          <VendorList vendors={connections} label={t("provider_rail_custom")} active={active} needle={needle} />
          <VendorList vendors={builtin} label={t("provider_rail_preset")} active={active} needle={needle} />
          {!builtin.length && !connections.length && <p role="status" className="px-3 text-sm text-muted-foreground">{t("provider_no_match")}</p>}
        </div>
        <div className="border-t border-border p-3">
          <Link className={buttonVariants({ variant: "outline", size: "sm", className: "w-full" })}
            href={providerSettingsPath({ newCustom: {} })} replace aria-current={active === "new" ? "page" : undefined}>
            <Plus aria-hidden data-icon="inline-start" /><span className="truncate">{t("add_custom_provider")}</span>
          </Link>
        </div>
      </nav>
      <Tabs className="min-h-0 min-w-0 flex-1" value={active} onValueChange={(id) => {
        const plan = vendor?.plans.find((p) => p.id === id);
        if (plan) navigate(plan.href, { replace: true });
      }}>
        {showPlans && (
          <div className="relative flex shrink-0 items-center gap-4 overflow-x-auto px-6 pt-4">
            <span className="shrink-0 text-base font-medium">{vendor.label}</span>
            <TabsList aria-label={t("provider_channels_aria")} className="shrink-0">
              {vendor.plans.map((plan) => (
                <TabsTrigger key={plan.id} value={plan.id}>
                  {plan.configured && <span aria-hidden className="size-1.5 rounded-full bg-good" />}
                  <span className="max-w-56 truncate">{plan.label}</span>
                </TabsTrigger>
              ))}
            </TabsList>
          </div>
        )}
        <TabsContent value={active} className="flex min-h-0 min-w-0 flex-col"
          role={showPlans ? "tabpanel" : "group"} tabIndex={showPlans ? 0 : -1}>
          {detail}
        </TabsContent>
      </Tabs>
    </div>
  );
}
