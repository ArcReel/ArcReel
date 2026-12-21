import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { ProviderGallery } from "./ProviderGallery";

it.each([false, true])("keeps sponsor actions separate in the shared card grid (configured=%s)", configured => {
  const sponsor = { url: "https://example.org/", order: 1, tagline: "平台简介", benefit: "新用户优惠" };
  const plan = {
    id: "modelgo", label: "ModelGo", configured, media: ["video"], models: 2,
    href: "/app/settings?provider=modelgo", description: "完整平台介绍", sponsor,
  };
  render(<ProviderGallery vendors={[{ id: "modelgo", label: "ModelGo", plans: [plan] }]}
    cap="video" query="" setQuery={vi.fn()} />);
  expect(screen.getByRole("heading", { name: configured ? "已启用" : "赞助商" })).toBeVisible();
  expect(screen.getByRole("link", { name: "ModelGo" })).toHaveAttribute("href", plan.href + "&cap=video");
  expect(screen.getByText(sponsor.benefit)).toHaveAttribute("title", sponsor.benefit);
  const website = screen.getByRole("link", { name: /官网/ });
  expect(website).toHaveAttribute("href", sponsor.url);
  expect(website).toHaveAttribute("target", "_blank");
  expect(website).toHaveClass("relative", "z-10");
  const card = website.closest(".sg-card-interactive");
  expect(card).toHaveClass("p-4", "ring-primary/30");
  expect(card?.parentElement).toHaveClass("@4xl/page:grid-cols-3");
});
