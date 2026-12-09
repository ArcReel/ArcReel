import { readdirSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "@playwright/test";
import {
  FROZEN_WORKBENCH_TAG,
  PROTECTED_CONTRACT_TAG,
  REGION_TRIAGE_MANIFEST,
  regionContractTag,
  type RegionTriageEntry,
} from "../support/region-triage.ts";

const REGIONS_DIR = join(import.meta.dirname, "..", "regions");

test("every spec in e2e/regions/ is classified in REGION_TRIAGE_MANIFEST with no drift", () => {
  const diskSpecs = readdirSync(REGIONS_DIR)
    .filter((name) => name.endsWith(".spec.ts"))
    .sort();
  const manifestSpecs = Object.keys(REGION_TRIAGE_MANIFEST).sort();

  expect(manifestSpecs).toEqual(diskSpecs);
  for (const [spec, entry] of Object.entries(REGION_TRIAGE_MANIFEST) as [string, RegionTriageEntry][]) {
    expect(entry.reason.trim().length, `${spec} must document a triage reason`).toBeGreaterThan(0);
    expect([PROTECTED_CONTRACT_TAG, FROZEN_WORKBENCH_TAG]).toContain(regionContractTag(entry.tier));
  }
});
