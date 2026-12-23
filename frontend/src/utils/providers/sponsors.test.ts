import { expect, it } from "vitest";
import type { SponsorPreset } from "@/types";
import { matchSponsorPreset } from "./sponsors";

const modelgo: SponsorPreset = {
  id: "modelgo", display_name: "ModelGo", icon_key: "modelgo", url: "https://modelgo.ai/", base_url: "https://api.modelgo.ai",
  discovery_format: "openai", tagline: "", benefit: "", order: 0,
};

it.each([
  ["https://api.modelgo.ai", "modelgo"],
  ["https://API.ModelGo.AI/v1/", "modelgo"],
  ["http://api.modelgo.ai:443/anything", "modelgo"],
  ["api.modelgo.ai/v1", "modelgo"],
  ["https://api.modelgo.ai./", "modelgo"],
  ["https://modelgo.ai", undefined],
  ["https://api.modelgo.ai.evil.example", undefined],
  ["https://relay.example.com/api.modelgo.ai", undefined],
  ["http://[bad", undefined],
  ["", undefined],
])("matches sponsors by hostname only (%s)", (baseUrl, expected) => {
  expect(matchSponsorPreset(baseUrl, [modelgo])?.id).toBe(expected);
});
