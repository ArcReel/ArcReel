import { providerSettingsPath, settingsSectionPath } from "@/app-routes";
import type { CustomProviderInfo, ProviderInfo, SponsorPreset } from "@/types";
import { createProviderLabel } from "@/utils/providers/provider-models";
import { matchSponsorPreset } from "@/utils/providers/sponsors";

export interface Plan {
  id: string;
  label: string;
  href: string;
  configured: boolean;
  media: string[];
  models: number;
  displayName?: string;
  description?: string;
  sponsor?: SponsorPreset;
}

export interface Vendor {
  id: string;
  label: string;
  icon?: string;
  initial?: string;
  plans: Plan[];
}

// 厂商只用于导航。方案、模型与凭证始终按服务端的供应商 ID 读写。
// 接口地址对应赞助商预设的自定义供应商带上该预设，卡片按赞助商展示。
export function providerGroups(
  providers: ProviderInfo[],
  custom: CustomProviderInfo[],
  newPlanLabel: string,
  endpointMedia: Record<string, string>,
  sponsors: readonly SponsorPreset[] = [],
) {
  const builtin = new Map<string, Vendor>();
  for (const provider of providers) {
    const id = provider.vendor_id || provider.id;
    let vendor = builtin.get(id);
    if (!vendor) {
      vendor = {
        id,
        label: provider.vendor_name || provider.display_name,
        icon: provider.vendor_icon || provider.id,
        plans: [],
      };
      builtin.set(id, vendor);
    }
    vendor.plans.push({
      id: provider.id,
      label: provider.plan_label || provider.display_name,
      href: providerSettingsPath({ preset: provider.id }),
      media: provider.media_types,
      models: Object.keys(provider.models).length,
      displayName: provider.display_name,
      description: provider.description,
      configured: provider.status === "ready",
    });
  }

  const comfy: Vendor = { id: "comfyui", label: "ComfyUI", icon: "comfyui", plans: [] };
  const connections: Vendor[] = [comfy];
  const label = createProviderLabel([...providers, ...custom].map((provider) => provider.display_name));
  for (const provider of custom) {
    const id = `custom-${provider.id}`;
    const comfyui = provider.discovery_format === "comfyui";
    const sponsor = comfyui ? undefined : matchSponsorPreset(provider.base_url, sponsors);
    const plan: Plan = {
      id,
      label: label(id, provider.display_name),
      href: providerSettingsPath({ custom: provider.id }),
      configured: true,
      media: provider.models.map((model) => endpointMedia[model.endpoint]),
      models: provider.models.length,
      sponsor,
    };
    if (comfyui) comfy.plans.push(plan);
    else connections.push({ id, label: plan.label, icon: sponsor?.icon_key, initial: Array.from(provider.display_name)[0], plans: [plan] });
  }
  comfy.plans.push({
    id: "comfyui-new",
    label: newPlanLabel,
    href: settingsSectionPath("providers", { custom: "new", provider: "comfyui" }),
    configured: false,
    media: ["image", "video"],
    models: 0,
  });
  return [...builtin.values(), ...connections];
}

// 还没有对应自定义供应商的赞助商预设，按展示顺序；点击后以预设新建自定义供应商。
export function sponsorsToOffer(custom: CustomProviderInfo[], sponsors: readonly SponsorPreset[]): SponsorPreset[] {
  const taken = new Set(
    custom
      .filter((provider) => provider.discovery_format !== "comfyui")
      .map((provider) => matchSponsorPreset(provider.base_url, sponsors)?.id),
  );
  return sponsors.filter((sponsor) => !taken.has(sponsor.id)).sort((a, b) => a.order - b.order);
}
