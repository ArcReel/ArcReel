import { providerSettingsPath, settingsSectionPath } from "@/app-routes";
import type { CustomProviderInfo, ProviderInfo } from "@/types";
import { createProviderLabel } from "@/utils/providers/provider-models";

interface Plan {
  id: string;
  label: string;
  href: string;
  configured: boolean;
}

export interface Vendor {
  id: string;
  label: string;
  icon?: string;
  initial?: string;
  plans: Plan[];
}

// 厂商只用于导航。方案、模型与凭证始终按服务端的供应商 ID 读写。
export function providerGroups(
  providers: ProviderInfo[],
  custom: CustomProviderInfo[],
  newPlanLabel: string,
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
      configured: provider.credential_count > 0,
    });
  }

  const comfy: Vendor = { id: "comfyui", label: "ComfyUI", plans: [] };
  const connections: Vendor[] = [comfy];
  const label = createProviderLabel([...providers, ...custom].map((provider) => provider.display_name));
  for (const provider of custom) {
    const id = `custom-${provider.id}`;
    const plan = {
      id,
      label: label(id, provider.display_name),
      href: providerSettingsPath({ custom: provider.id }),
      configured: true,
    };
    if (provider.discovery_format === "comfyui") comfy.plans.push(plan);
    else connections.push({ id, label: plan.label, initial: Array.from(provider.display_name)[0], plans: [plan] });
  }
  comfy.plans.push({
    id: "comfyui-new",
    label: newPlanLabel,
    href: settingsSectionPath("providers", { custom: "new", provider: "comfyui" }),
    configured: false,
  });
  return { builtin: Array.from(builtin.values()), connections };
}
