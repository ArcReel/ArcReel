import { expect, it } from "vitest";
import { previewAspect } from "./preview-aspect";

it("uses landscape for unknown projects and the content mode when no aspect is set", () => {
  expect(previewAspect(null)).toBe("16:9");
  expect(previewAspect({ content_mode: "narration" })).toBe("9:16");
  expect(previewAspect({ content_mode: "ad" })).toBe("9:16");
  expect(previewAspect({ content_mode: "drama" })).toBe("16:9");
});
