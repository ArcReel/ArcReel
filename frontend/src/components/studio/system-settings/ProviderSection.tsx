import { ProviderDetailSkeleton, ProviderGallerySkeleton } from "../shared/StudioSkeleton";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useSearch } from "wouter";
import { ArrowLeft } from "lucide-react";
import { useTranslation } from "react-i18next";
import { providerSettingsPath, settingsSectionPath } from "@/app-routes";
import { useProviderCatalog } from "@/hooks/useProviderCatalog";
import { useAppStore } from "@/stores/app-store";
import { useEndpointCatalogStore } from "@/stores/endpoint-catalog-store";
import { ProviderGallery } from "./ProviderGallery";
import { Button, buttonVariants } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ProviderDetail } from "./ProviderDetail";
import { CustomProviderDetail } from "./CustomProviderDetail";
import { CustomProviderForm } from "./CustomProviderForm";
import { providerGroups, sponsorsToOffer } from "./providerGroups";
import { DetailPane } from "@/components/studio/shared/DetailPane";

export function ProviderSection() {
  const { t, i18n } = useTranslation(["dashboard", "common"]);
  const { providers, customProviders, sponsors, loading, settled, error, reload, refresh } = useProviderCatalog(i18n.language);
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
  const sponsorId = creating && !comfy ? params.get("sponsor") : null;
  const sponsor = sponsors.find((s) => s.id === sponsorId);
  const endpointMedia = useEndpointCatalogStore((s) => s.endpointToMediaType);
  const fetchCatalog = useEndpointCatalogStore((s) => s.fetch);
  useEffect(() => {
    if (customProviders.length) void fetchCatalog();
  }, [customProviders.length, fetchCatalog]);
  const vendors = useMemo(
    () => providerGroups(providers, customProviders, t("provider_new_plan"), endpointMedia, sponsors),
    [providers, customProviders, t, endpointMedia, sponsors],
  );
  const vendor = vendors.find((v) => v.plans.some((p) => p.id === active));
  const cap = params.get("cap");
  const hub = settingsSectionPath("providers", cap ? { cap } : {});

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

  if (error && !active) {
    return (
      <div role="alert" className="flex flex-col items-start gap-3 p-6">
        <p className="text-sm font-medium text-warn">{t("common:load_failed")}</p>
        <p className="text-sm text-subtle-foreground">{error}</p>
        <Button variant="outline" size="sm" onClick={reload}>{t("common:retry")}</Button>
      </div>
    );
  }
  if (loading && !active) return <ProviderGallerySkeleton />;

  if (!active) {
    return (
      <ProviderGallery vendors={vendors} sponsors={sponsorsToOffer(customProviders, sponsors)}
        cap={cap} query={query} setQuery={setQuery} />
    );
  }
  const choices = vendors.map((v) => ({ label: v.label, value: (v.plans.find((p) => p.configured) ?? v.plans[0]).href }));
  const showPlans = vendor && vendor.plans.length > 1;
  // 赞助商预设随供应商目录读取；首次直接打开带预设的新建地址时等目录读完再预填，重试时保留已挂载表单。
  const detail = creating && sponsorId && !sponsor && loading && !settled ? (
    <DetailPane><ProviderDetailSkeleton /></DetailPane>
  ) : creating ? (
    <CustomProviderForm
      key={JSON.stringify([active, endpoint, baseUrl, sponsor?.id])}
      initialBaseUrl={baseUrl}
      initialEndpoint={endpoint}
      sponsor={sponsor}
      sponsors={sponsors}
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
      sponsors={sponsors}
      autoVerify={autoVerifyCustomId === Number(custom)}
      onAutoVerifyConsumed={() => setAutoVerifyCustomId(null)}
      onDeleted={() => {
        refreshAfterSave();
        if (currentSearch.current === search) navigate(hub, { replace: true });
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
    <Tabs className="sg-settings-enter min-h-0 min-w-0 flex-1 gap-0" value={active} onValueChange={(id) => {
      const plan = vendor?.plans.find((p) => p.id === id);
      if (plan) navigate(cap ? plan.href + "&cap=" + encodeURIComponent(cap) : plan.href, { replace: true });
    }}>
      <div className="mx-auto flex w-full max-w-4xl shrink-0 flex-wrap items-center justify-between gap-2 px-4 pt-5 pb-1 sm:px-6 xl:px-8">
        {error && (
          <div role="alert" className="flex w-full items-center justify-between gap-3 rounded-xl bg-warn/10 px-3 py-2 text-xs ring-1 ring-warn/30">
            <span className="text-warn">{t("common:load_failed")}: {error}</span>
            <Button variant="outline" size="xs" onClick={reload}>{t("common:retry")}</Button>
          </div>
        )}
        <div className="flex min-w-0 items-center gap-2">
          <Link className={buttonVariants({ variant: "ghost", size: "sm", className: "-ml-2 text-muted-foreground hover:text-foreground max-md:min-h-[40px]" })} href={hub} replace>
            <ArrowLeft aria-hidden />{t("provider_back")}
          </Link>
          <span aria-hidden className="text-sm text-muted-foreground">/</span>
          <Select items={choices} value={vendor ? choices[vendors.indexOf(vendor)].value : null}
            onValueChange={(href) => { if (href) navigate(href, { replace: true }); }}>
            <SelectTrigger size="sm" aria-label={t("provider_list")} className="min-w-0 max-w-64 max-md:min-h-[40px]">
              <SelectValue placeholder={t("provider_list")} />
            </SelectTrigger>
            <SelectContent>
              {choices.map(({ value, label }) => <SelectItem key={value} value={value}>{label}</SelectItem>)}
            </SelectContent>
          </Select>
        </div>
        {showPlans && (
          <TabsList aria-label={t("provider_channels_aria")} className="max-w-full overflow-x-auto">
            {vendor.plans.map((plan) => (
              <TabsTrigger key={plan.id} value={plan.id}>
                {plan.configured && <span aria-hidden className="size-1.5 rounded-full bg-good" />}
                <span className="max-w-56 truncate">{plan.label}</span>
              </TabsTrigger>
            ))}
          </TabsList>
        )}
      </div>
      <TabsContent value={active} data-onboarding="provider-detail" className="flex min-h-0 min-w-0 flex-col"
        role={showPlans ? "tabpanel" : "group"} tabIndex={showPlans ? 0 : -1}>
        {detail}
      </TabsContent>
    </Tabs>
  );
}
