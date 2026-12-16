import { expect, it } from "vitest";
import i18n from "@/i18n";
import { episodeDisplayName } from "./episode-display";

it("保留与英文集数连写的序数词", () => {
  const title = "Episode 2nd Chance";
  expect(episodeDisplayName([{ episode: 2, title }], 2, i18n.t)).toBe(title);
});
