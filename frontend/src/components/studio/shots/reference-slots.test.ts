import { expect, it } from "vitest";
import type { ProjectData } from "@/types";
import {
  changeShotAsset,
  deriveStoryboardReferenceSlots,
  mentionToText,
  removeMentionTokens,
  removeShotAssetAndMentions,
  syncShotAssetsFromPrompt,
} from "./reference-slots";

const project: ProjectData = {
  title: "Ad", style: "", episodes: [], content_mode: "ad",
  products: {
    Cup: { description: "", product_sheet: "sheet.png", reference_images: ["./sheet.png", "cup.jpg"] },
    Box: { description: "", reference_images: ["cup.jpg", "box.png"] },
    Tea: { description: "" },
  },
  characters: {
    Lin: { description: "", character_sheet: "lin.png", derivatives: {
      Coat: { description: "", character_sheet: "coat.png", views: { side: "side.png" } },
    } },
    Kai: { description: "" },
  },
  scenes: { Hall: { description: "", derivatives: { Night: { description: "", scene_sheet: "night.png" } } } },
  props: { Café: { description: "", prop_sheet: "café.png" } },
};
const material = { id: "m1", name: "Mood", relative_path: "materials/mood.png" };
const extra = { id: "m2", name: "Light", relative_path: "materials/light.png" };

it("numbers distinct product sheets and originals before selected looks, settings, props, materials and continuity", () => {
  const model = deriveStoryboardReferenceSlots({
    project, kind: "shots", value: {
      products_in_shot: ["Cup", "Tea", "Box"], characters_in_shot: ["Kai", "Lin/Coat", "Ghost"],
      reference_views: { "Lin/Coat": ["side", "back"] }, scenes: ["Hall/Night"], props: ["Cafe\u0301"],
      extra_reference_materials: ["m1"], shot_reference: { episode: 1, shot_id: "E1S01" },
      image_prompt: "@[Tea] @[Kai] @[Ghost] @[Lin] @[Lin] @[Lin/Coat] @[Café] @[Hall]",
    },
    linkedImage: "board.png", materials: [material], extra: [material, extra, { ...extra, id: "m3", relative_path: "cafe\u0301.png" }],
  });
  expect(model.slots.filter(slot => slot.slotIndex).map(slot => [slot.slotIndex, slot.imagePath])).toEqual([
    [1, "sheet.png"], [2, "cup.jpg"], [3, "box.png"], [4, "side.png"], [5, "coat.png"],
    [6, "night.png"], [7, "café.png"], [8, "materials/mood.png"], [9, "board.png"], [10, "materials/light.png"],
  ]);
  expect(model.slots.filter(slot => !slot.slotIndex).map(slot => [slot.name, slot.status])).toEqual([
    ["Tea", "text"], ["Kai", "missing"], ["Ghost", "unknown"], ["Light", undefined],
  ]);
  expect(Object.fromEntries(model.slotIndexByName)).toEqual({ Cup: 1, Box: 3, "Lin/Coat": 4, "Hall/Night": 6, Café: 7 });
  expect([...model.unboundMentions]).toEqual(["Lin", "Hall"]);
  expect(model.unknownMentions).toEqual(["Ghost"]);
});

it.each([["segments", "characters_in_segment"], ["scenes", "characters_in_scene"]] as const)(
  "binds the correct %s fields, ignores unavailable product choices and skips missing continuity images", (kind, field) => {
    const value = { [field]: ["Lin"], reference_views: { Lin: ["back", "front"] as ("back" | "front")[] },
      shot_reference: { episode: 1, shot_id: "E1S01" }, image_prompt: "@[Lin] @[Café]" };
    const model = deriveStoryboardReferenceSlots({ project, kind, value, extra: [extra] });
    expect(model.candidates.product).toBeUndefined();
    expect(model.slots.map(slot => [slot.name, slot.slotIndex])).toEqual([["Lin", 1], ["E1S01", undefined], ["Light", 2]]);
    expect(changeShotAsset(kind, value, { type: "character", name: "Lin" }, true)).toEqual({});
    expect(changeShotAsset(kind, value, { type: "character", name: "Lin" }, false)).toEqual({ [field]: [], reference_views: null });
    expect(changeShotAsset(kind, value, { type: "prop", name: "Café" }, true)).toEqual({ props: ["Café"] });
    expect(changeShotAsset(kind, value, { type: "product", name: "Cup" }, true)).toEqual({});
  },
);

it("converts only the chosen mention to text, preserving punctuation and other names", () => {
  expect(mentionToText("看@[Lin/Coat]，@[Lin]！\n@[Lin/Coat]。", "Lin/Coat")).toBe("看Lin/Coat，@[Lin]！\nLin/Coat。");
});

it("removes mention tokens cleanly and syncs only prompt-mention deltas without touching manual refs", () => {
  expect(removeMentionTokens("近景，@[Lin/Coat] 站在 @[Hall/Night]，手持 @[Café]", "Lin/Coat")).toBe(
    "近景，站在 @[Hall/Night]，手持 @[Café]",
  );
  expect(removeMentionTokens("@[Lin/Coat]", "Lin/Coat")).toBe("");

  const shot = {
    characters_in_shot: ["Lin/Coat"],
    scenes: ["Hall/Night"],
    props: ["Café"],
    image_prompt: "近景，@[Lin/Coat] 站在雨里",
  };
  expect(removeShotAssetAndMentions("shots", shot, { type: "character", name: "Lin/Coat" })).toEqual({
    characters_in_shot: [],
    image_prompt: "近景，站在雨里",
  });

  const { assetsByKey } = deriveStoryboardReferenceSlots({ project, kind: "shots", value: shot });
  // Removing last mention removes that asset while leaving manual non-mentioned scenes/props intact
  expect(syncShotAssetsFromPrompt("shots", shot, "近景，空镜", ["Lin/Coat"], [], assetsByKey)).toEqual({
    image_prompt: "近景，空镜",
    characters_in_shot: [],
  });
  // Adding a new mention binds it without touching existing manual refs
  expect(syncShotAssetsFromPrompt("shots", shot, "近景，@[Lin/Coat] 遇到 @[Kai]", ["Lin/Coat"], ["Lin/Coat", "Kai"], assetsByKey)).toEqual({
    image_prompt: "近景，@[Lin/Coat] 遇到 @[Kai]",
    characters_in_shot: ["Lin/Coat", "Kai"],
  });
});
