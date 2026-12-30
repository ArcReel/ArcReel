import { expect, it } from "vitest";
import type { ProjectData } from "@/types";
import {
  buildProjectPatch, deriveForm, formEqual, mergeSettingsEdits, pendingStyleUpload, tabDirty,
} from "./project-settings-form";

const defaults = { video: "", videoI2V: "", videoR2V: "", image: "", imageT2I: "", imageI2I: "" };
const facts = { contentMode: "drama", generationRoute: "storyboard" } as const;
function form(fields: Partial<ProjectData> = {}) {
  return deriveForm({
    title: "Demo", content_mode: "drama", episodes: [], characters: {}, style: "", ...fields,
  }, "demo", defaults, null);
}

it("round-trips storyboard character voice binding without unrelated changes", () => {
  const bound = form({ character_voice_binding: "reference_audio" });
  expect(buildProjectPatch(bound, form(), facts, defaults)).toEqual({ character_voice_binding: "reference_audio" });
  expect(buildProjectPatch(form(), bound, facts, defaults)).toEqual({ character_voice_binding: "prompt" });
});

it("tracks text-only edits, clearing the preset and legacy style when switching to custom style", () => {
  const preset = form({ style_template_id: "live_premium_drama" });
  const text = form({ style_description: "淡彩" });
  expect(tabDirty("style", text, form())).toBe(true);
  expect(buildProjectPatch(text, preset, facts, defaults)).toEqual({
    style_template_id: null, style_description: "淡彩", style: "",
  });
  expect(buildProjectPatch(text, form({ style: "动漫" }), facts, defaults)).toEqual({
    style_description: "淡彩", style: "",
  });
  expect(buildProjectPatch(preset, text, facts, defaults)).toEqual({ style_template_id: "live_premium_drama" });
  expect(buildProjectPatch(form(), text, facts, defaults)).toEqual({ style_description: "" });
  expect(formEqual(text, form({ style_description: "淡彩" }))).toBe(true);
});

it("sends only the changed parts of a custom style", () => {
  const saved = form({ style_image: "ref.png", style_description: "淡彩" });
  const text = form({ style_description: "淡彩" });
  expect(buildProjectPatch(text, saved, facts, defaults)).toEqual({ clear_style_image: true });
  expect(buildProjectPatch(form(), saved, facts, defaults)).toEqual({ clear_style_image: true, style_description: "" });
  const image = form({ style_image: "ref.png" });
  expect(buildProjectPatch(image, saved, facts, defaults)).toEqual({ style_description: "", style: "" });
  expect(pendingStyleUpload(image, saved)).toBeNull();
});

it("keeps edits made during upload without submitting the same file again", () => {
  const base = form();
  const file = new File(["png"], "image.png");
  const style = { kind: "custom", description: "初稿", preview: "blob:image", file } as const;
  const submitted = { ...base, style };
  expect(pendingStyleUpload(submitted, base)).toBe(file);
  expect(buildProjectPatch(submitted, base, facts, defaults)).toEqual({ style_description: "初稿", style: "" });
  const current = { ...base, style: { ...style, description: "续写" } };
  const saved = form({ style_image: "ref.png", style_description: "初稿" });
  const merged = mergeSettingsEdits({ base, submitted, current, saved, value: saved });
  expect(pendingStyleUpload(merged.value, saved)).toBeNull();
  expect(buildProjectPatch(merged.value, saved, facts, defaults)).toEqual({ style_description: "续写", style: "" });
});

it("preserves and clears direction with the project narration override", () => {
  const base = { audio_backend: "custom-1/reader", narration_voice: "Ada" };
  const directed = form({ ...base, narration_direction: "warmly" });
  expect(buildProjectPatch(directed, form(base), facts, defaults)).toEqual({ narration_direction: "warmly" });
  expect(buildProjectPatch(form(base), directed, facts, defaults)).toEqual({ narration_direction: null });
  expect(buildProjectPatch(form(), directed, facts, defaults)).toEqual({ audio_backend: null });
});
