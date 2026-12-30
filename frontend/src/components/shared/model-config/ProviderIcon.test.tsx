import { render } from "@testing-library/react";
import { expect, it } from "vitest";
import { ProviderIcon } from "./ProviderIcon";

it.each(["breezeblue", "BreezeBlue"])("renders the BreezeBlue mark for %s", (providerId) => {
  const { container } = render(<ProviderIcon providerId={providerId} className="size-5" />);
  expect(container.querySelector("svg")).toHaveClass("size-5");
});
