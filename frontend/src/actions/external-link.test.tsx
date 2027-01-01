import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useOnboardingStore } from "@/stores/onboarding-store";
import { externalLinkClick } from "./external-link";

afterEach(() => {
  vi.unstubAllGlobals();
  useOnboardingStore.setState(useOnboardingStore.getInitialState(), true);
});

it.each([
  { active: false, seen: true, surface: "settings" },
  { active: false, seen: false, surface: "onboarding" },
  { active: true, seen: true, surface: "onboarding" },
])("sends only a hostname during $surface (active=$active, seen=$seen) and leaves navigation alone", ({ active, seen, surface }) => {
  const send = vi.fn().mockRejectedValue(new Error("offline"));
  vi.stubGlobal("fetch", send);
  render(<a target="_blank" href="https://user:pass@Docs.Example.org:1234/private?key=secret#fragment" onClick={externalLinkClick("docs")} rel="noreferrer">Docs</a>);
  useOnboardingStore.setState({ active, seen });
  expect(fireEvent.click(screen.getByRole("link"))).toBe(true);
  expect(send).toHaveBeenCalledOnce();
  const [url, request] = send.mock.calls[0];
  expect(url).toBe("/api/v1/external-link/event");
  expect(JSON.parse(request.body)).toEqual({ category: "docs", target_host: "docs.example.org", surface });
});

it.each(["mailto:user@example.org", "http://127.0.0.1/path", "http://[::1]/", "https://localhost/"])(
  "skips %s before sending",
  (href) => {
    const send = vi.fn();
    vi.stubGlobal("fetch", send);
    render(<a target="_blank" href={href} onClick={externalLinkClick("provider_site")} rel="noreferrer">Site</a>);
    expect(fireEvent.click(screen.getByRole("link"))).toBe(true);
    expect(send).not.toHaveBeenCalled();
  },
);
