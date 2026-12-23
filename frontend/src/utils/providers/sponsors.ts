import type { SponsorPreset } from "@/types";

function hostname(url: string | null | undefined): string | null {
  const text = (url ?? "").trim();
  if (!text) return null;
  try {
    return new URL(text.includes("://") ? text : `https://${text}`).hostname.replace(/\.$/, "").toLowerCase() || null;
  } catch {
    return null;
  }
}

// 只在显示时按主机名对应，不看协议、端口与路径；供应商本身照常保存为普通自定义供应商。
export function matchSponsorPreset(baseUrl: string | null | undefined, sponsors: readonly SponsorPreset[]): SponsorPreset | undefined {
  const host = hostname(baseUrl);
  return host === null ? undefined : sponsors.find((sponsor) => hostname(sponsor.base_url) === host);
}
