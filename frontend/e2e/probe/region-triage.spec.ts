import { execFileSync } from "node:child_process";
import { readdirSync } from "node:fs";
import { createRequire } from "node:module";
import { basename, join } from "node:path";
import { expect, test } from "@playwright/test";
import {
  FROZEN_WORKBENCH_TAG,
  PROTECTED_CONTRACT_TAG,
  REGION_TRIAGE_MANIFEST,
  regionContractTag,
  type RegionTriageEntry,
} from "../support/region-triage.ts";

const FRONTEND_DIR = join(import.meta.dirname, "..", "..");
const REGIONS_DIR = join(import.meta.dirname, "..", "regions");
const require = createRequire(import.meta.url);

interface PlaywrightJsonSpec {
  readonly title: string;
  readonly tags?: readonly string[];
}

interface PlaywrightJsonSuite {
  readonly file?: string;
  readonly specs?: readonly PlaywrightJsonSpec[];
  readonly suites?: readonly PlaywrightJsonSuite[];
}

interface PlaywrightListReport {
  readonly suites: readonly PlaywrightJsonSuite[];
}

interface CollectedRegionTest {
  readonly specFile: string;
  readonly title: string;
  readonly tags: readonly string[];
}

function collectRegionTests(): CollectedRegionTest[] {
  const cliPath = require.resolve("@playwright/test/cli");
  const env: NodeJS.ProcessEnv = { ...process.env };
  delete env.E2E_LIVE;
  delete env.E2E_PREBUILT;
  delete env.PLAYWRIGHT_JSON_OUTPUT_FILE;
  delete env.PLAYWRIGHT_JSON_OUTPUT_NAME;
  delete env.TEST_WORKER_INDEX;

  const stdout = execFileSync(process.execPath, [cliPath, "test", "--list", "--reporter=json", "regions/"], {
    cwd: FRONTEND_DIR,
    env,
    encoding: "utf8",
    maxBuffer: 16 * 1024 * 1024,
  });
  const report = JSON.parse(stdout) as PlaywrightListReport;
  const collected: CollectedRegionTest[] = [];

  const visit = (suite: PlaywrightJsonSuite, rootFile: string | undefined) => {
    const file = rootFile ?? suite.file;
    for (const spec of suite.specs ?? []) {
      collected.push({
        specFile: file ? basename(file) : "",
        title: spec.title,
        tags: spec.tags ?? [],
      });
    }
    for (const child of suite.suites ?? []) {
      visit(child, file);
    }
  };

  for (const suite of report.suites) {
    visit(suite, suite.file);
  }
  return collected;
}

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

test("every collected test in e2e/regions/ carries exactly one triage tier tag", () => {
  const protectedTag = PROTECTED_CONTRACT_TAG.replace(/^@/, "");
  const frozenTag = FROZEN_WORKBENCH_TAG.replace(/^@/, "");
  const tierTags = new Set([protectedTag, frozenTag]);

  const collected = collectRegionTests();
  expect(collected.length).toBeGreaterThan(0);

  const untagged: string[] = [];
  const multiTagged: string[] = [];
  const seenSpecs = new Set<string>();

  for (const item of collected) {
    seenSpecs.add(item.specFile);
    const matched = item.tags.filter((tag) => tierTags.has(tag));
    if (matched.length === 0) {
      untagged.push(`${item.specFile}: ${item.title}`);
    } else if (matched.length > 1) {
      multiTagged.push(`${item.specFile}: ${item.title} (${matched.join(", ")})`);
    }
  }

  expect(untagged, "Every region test (including standalone test(...)) must carry a triage tier tag").toEqual([]);
  expect(multiTagged, "Region tests must not carry both @non-workbench and @workbench-frozen").toEqual([]);

  const diskSpecs = readdirSync(REGIONS_DIR)
    .filter((name) => name.endsWith(".spec.ts"))
    .sort();
  expect([...seenSpecs].sort()).toEqual(diskSpecs);

  // Lobby-only onboarding accessibility & keyboard-focus contracts must stay protected.
  const protectedOnboardingTitles = [
    "首次进入大厅：欢迎气泡居中，遮罩盖住页面",
    "第 6 步：空大厅上方出现「示例项目」区块，空状态保持不变",
    "已有新建项目向导时启动引导：焦点只归气泡，结束后归还对话框",
  ];
  for (const title of protectedOnboardingTitles) {
    const matches = collected.filter((item) => item.specFile === "onboarding.spec.ts" && item.title === title);
    expect(matches.length, `Expected collected onboarding lobby test: ${title}`).toBeGreaterThan(0);
    for (const match of matches) {
      expect(match.tags, `Lobby onboarding test must stay @non-workbench: ${title}`).toContain(protectedTag);
    }
  }
});
