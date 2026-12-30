import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { DraftBadge, isDraftUpgradable } from "./DraftBadge";

describe("DraftBadge", () => {
  it("renders draft resolution and remaining expiry for active draft", () => {
    render(
      <DraftBadge
        stageRole="draft"
        draftStatus="upgradable"
        draftResolution="480p"
        remainingSeconds={5 * 86400}
        showExpiry
      />,
    );
    const badge = screen.getByTestId("video-draft-badge");
    expect(badge).toHaveTextContent("样片 480p");
    expect(badge).toHaveTextContent("剩 5 天");
  });

  it("treats both upgradable and expiring_soon drafts as upgradable", () => {
    expect(isDraftUpgradable("upgradable")).toBe(true);
    expect(isDraftUpgradable("expiring_soon")).toBe(true);
    expect(isDraftUpgradable("expired")).toBe(false);
    expect(isDraftUpgradable("invalidated")).toBe(false);
    expect(isDraftUpgradable("incompatible")).toBe(false);
    expect(isDraftUpgradable(null)).toBe(false);
  });

  it("shows the channel mismatch instead of a misleading countdown", () => {
    render(<DraftBadge stageRole="draft" draftStatus="incompatible" remainingSeconds={3600} showExpiry />);
    expect(screen.getByTestId("video-draft-badge")).toHaveTextContent(/^暂不可转正片$/);
  });

  it("renders expired state for expired draft", () => {
    render(
      <DraftBadge
        stageRole="draft"
        draftStatus="expired"
        draftResolution="480p"
        showExpiry
      />,
    );
    expect(screen.getByTestId("video-draft-badge")).toHaveTextContent("样片已过期");
  });

  it("renders provenance badge for upgraded final version", () => {
    render(
      <DraftBadge
        stageRole="final"
        upgradedFromVersion={2}
        upgradedResolution="1080p"
      />,
    );
    expect(screen.getByTestId("video-upgraded-badge")).toHaveTextContent("1080p 正片 · 来自 v2");
  });

  it("renders nothing for plain direct final video", () => {
    const { container } = render(<DraftBadge stageRole="final" />);
    expect(container).toBeEmptyDOMElement();
  });
});
