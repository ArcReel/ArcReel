import type { ProviderInfo } from "@/types";

export interface ProviderChannelOption {
  providerId: string;
  tabLabel: string;
  credentialCount: number;
}

export interface PresetRailEntry {
  railItemId: string;
  iconProviderId: string;
  displayName: string;
  credentialCount: number;
  targetProviderId: string;
}

interface DynamicVendorGroup {
  vendorId: string;
  displayName: string;
  iconProviderId: string;
  channels: ProviderChannelOption[];
}

function presetRailId(providerId: string): string {
  return `preset:${providerId}`;
}

function vendorRailId(vendorId: string): string {
  return `preset-vendor:${vendorId}`;
}

function groupByVendor(providers: readonly ProviderInfo[]): Map<string, DynamicVendorGroup> {
  const grouped = new Map<string, ProviderInfo[]>();
  for (const provider of providers) {
    const key = provider.vendor_id || provider.id;
    const list = grouped.get(key);
    if (list) list.push(provider);
    else grouped.set(key, [provider]);
  }
  const result = new Map<string, DynamicVendorGroup>();
  for (const [vendorId, items] of grouped.entries()) {
    const first = items[0];
    result.set(vendorId, {
      vendorId,
      displayName: first.vendor_name || first.display_name,
      iconProviderId: first.vendor_icon || first.id,
      channels: items.map((item) => ({
        providerId: item.id,
        tabLabel: item.plan_label || item.display_name,
        credentialCount: item.credential_count,
      })),
    });
  }
  return result;
}

function resolveMultiChannelGroup(
  providers: readonly ProviderInfo[],
  providerId: string,
): DynamicVendorGroup | null {
  const provider = providers.find((item) => item.id === providerId);
  if (!provider) return null;
  const vendorId = provider.vendor_id || provider.id;
  const group = groupByVendor(providers).get(vendorId);
  return group && group.channels.length >= 2 ? group : null;
}

export function buildPresetRailEntries(
  providers: readonly ProviderInfo[],
  activeProviderId: string | null,
): PresetRailEntry[] {
  const groups = groupByVendor(providers);
  const emittedVendors = new Set<string>();
  const entries: PresetRailEntry[] = [];

  for (const provider of providers) {
    const vendorId = provider.vendor_id || provider.id;
    if (emittedVendors.has(vendorId)) continue;
    emittedVendors.add(vendorId);

    const group = groups.get(vendorId);
    if (group && group.channels.length >= 2) {
      const stayOnCurrent =
        activeProviderId !== null && group.channels.some((ch) => ch.providerId === activeProviderId);
      entries.push({
        railItemId: vendorRailId(vendorId),
        iconProviderId: group.iconProviderId,
        displayName: group.displayName,
        credentialCount: group.channels.reduce((sum, ch) => sum + ch.credentialCount, 0),
        targetProviderId: stayOnCurrent ? activeProviderId : group.channels[0].providerId,
      });
      continue;
    }

    entries.push({
      railItemId: presetRailId(provider.id),
      iconProviderId: provider.vendor_icon || provider.id,
      displayName: provider.display_name,
      credentialCount: provider.credential_count,
      targetProviderId: provider.id,
    });
  }

  return entries;
}

export function resolvePresetRailActiveId(providers: readonly ProviderInfo[], providerId: string): string {
  const group = resolveMultiChannelGroup(providers, providerId);
  return group ? vendorRailId(group.vendorId) : presetRailId(providerId);
}

export function resolveVendorChannels(
  providers: readonly ProviderInfo[],
  providerId: string,
): ProviderChannelOption[] | undefined {
  return resolveMultiChannelGroup(providers, providerId)?.channels;
}
