import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { CustomProviderInfo, SponsorPreset } from "@/types";
import { systemApi } from "@/api/system";
import { ProviderGallery } from "./ProviderGallery";
import { providerGroups, sponsorsToOffer } from "./providerGroups";

const sponsor: SponsorPreset = {
  id: "modelgo", display_name: "ModelGo", icon_key: "modelgo", url: "https://example.org/",
  base_url: "https://api.modelgo.ai", discovery_format: "openai", tagline: "平台简介", benefit: "新用户优惠", order: 0,
};

it.each([false, true])("shows a sponsor card until a custom provider on its host is enabled (configured=%s)", configured => {
  const custom = configured
    ? [{ id: 7, display_name: "我的 ModelGo", discovery_format: "openai", base_url: "https://API.modelgo.ai/v1",
      models: [{ endpoint: "minimax-h3" }] } as CustomProviderInfo]
    : [];
  render(<ProviderGallery vendors={providerGroups([], custom, "新方案", { "minimax-h3": "video" }, [sponsor])}
    sponsors={sponsorsToOffer(custom, [sponsor])} cap="video" query="" setQuery={vi.fn()} />);

  expect(screen.getByRole("heading", { name: configured ? "已启用" : "赞助商" })).toBeVisible();
  expect(screen.queryByRole("heading", { name: configured ? "赞助商" : "已启用" })).not.toBeInTheDocument();
  const href = configured ? "/app/settings?section=providers&custom=7" : "/app/settings?section=providers&custom=new&sponsor=modelgo";
  expect(screen.getByRole("link", { name: configured ? "我的 ModelGo" : "ModelGo" })).toHaveAttribute("href", href + "&cap=video");
  expect(screen.getByText(sponsor.benefit)).toHaveAttribute("title", sponsor.benefit);
  const website = screen.getByRole("link", { name: /官网/ });
  expect(website).toHaveAttribute("href", sponsor.url);
  expect(website).toHaveAttribute("target", "_blank");
  const report = vi.spyOn(systemApi, "recordExternalLink").mockResolvedValue();
  fireEvent.click(website);
  expect(report).toHaveBeenCalledWith({ category: "provider_site", target_host: "example.org", surface: "settings" });
  expect(website).toHaveClass("relative", "z-10");
  const card = website.closest(".sg-card-interactive");
  expect(card).toHaveClass("p-4", "ring-primary/30");
  expect(card?.parentElement).toHaveClass("@4xl/page:grid-cols-3");
});
