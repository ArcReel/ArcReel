import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ProviderIcon } from "./ProviderIcon";

describe("ProviderIcon", () => {
  it("falls back to a monogram badge for an unknown provider", () => {
    render(<ProviderIcon providerId="zeta" />);
    expect(screen.queryByTestId("lobehub-stub-icon")).not.toBeInTheDocument();
    expect(screen.getByText("z")).toBeInTheDocument();
  });

  const WIRED_BUILTIN_PROVIDER_IDS = [
    "gemini-aistudio",
    "gemini-vertex",
    "grok",
    "ark",
    "ark-agent-plan",
    "dashscope",
    "minimax",
    "openai",
    "vidu",
    "kling",
  ];
  it.each(WIRED_BUILTIN_PROVIDER_IDS)("renders a brand icon for built-in provider %s", (providerId) => {
    render(<ProviderIcon providerId={providerId} />);
    expect(screen.getByTestId("lobehub-stub-icon")).toBeInTheDocument();
  });

  it("renders the full first Unicode character in the monogram fallback", () => {
    render(<ProviderIcon providerId="𠮷-provider" />);
    expect(screen.queryByTestId("lobehub-stub-icon")).not.toBeInTheDocument();
    expect(screen.getByText("𠮷")).toBeInTheDocument();
  });
});
