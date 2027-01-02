import { render } from "@testing-library/react";
import { expect, it } from "vitest";
import { ProviderIcon } from "./ProviderIcon";

it.each(["breezeblue", "BreezeBlue"])("renders the BreezeBlue mark for %s", (providerId) => {
  const { container } = render(<ProviderIcon providerId={providerId} className="size-5" />);
  expect(container.querySelector("svg")).toHaveClass("size-5");
  expect(container.querySelector("svg path")).toHaveAttribute("d", "M3 10h11a3.5 3.5 0 1 0-3.5-3.5");
});

it("renders the agent icon in the requested size", () => {
  const { container } = render(<ProviderIcon providerId="agent-7" className="size-5" />);
  expect(container.querySelector("svg")).toHaveClass("lucide-bot", "size-5");
});
