import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { VideoModelSpecBar } from "./VideoModelSpecBar";

it("uses a neutral text badge unless requested reference audio falls back", () => {
  const props = { durations: [4], resolutions: ["720p"], tier: "soft" as const };
  const { rerender } = render(<VideoModelSpecBar {...props} />);
  expect(screen.getByRole("note", { name: /文字描述音色/ })).toHaveClass("text-muted-foreground");
  rerender(<VideoModelSpecBar {...props} voiceFallback />);
  expect(screen.getByRole("note", { name: /不支持.*参考音频/ })).toHaveClass("text-warn");
});
