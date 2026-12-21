import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import {
  extractVersionsFromReleaseDir,
  parseArtifactVersion,
  planPrune,
} from "../../../scripts/prune-r2.mjs";

describe("prune-r2", () => {
  it("extracts semver only from direct ArcReel release artifacts", () => {
    expect(parseArtifactVersion("ArcReel-0.41.0-arm64.dmg")).toBe("0.41.0");
    expect(parseArtifactVersion("ArcReel-0.41.0-arm64.dmg.blockmap")).toBe(
      "0.41.0",
    );
    expect(parseArtifactVersion("ArcReel-0.41.0-arm64-mac.zip")).toBe("0.41.0");
    expect(parseArtifactVersion("ArcReel-0.41.0-arm64-mac.zip.blockmap")).toBe(
      "0.41.0",
    );
    expect(parseArtifactVersion("ArcReel-0.41.0-x64-setup.exe")).toBe("0.41.0");
    expect(parseArtifactVersion("ArcReel-0.41.0-x64-setup.exe.blockmap")).toBe(
      "0.41.0",
    );
    expect(parseArtifactVersion("latest-mac.yml")).toBeNull();
    expect(parseArtifactVersion("latest.yml")).toBeNull();
    expect(parseArtifactVersion("SHA256SUMS.txt")).toBeNull();
    expect(parseArtifactVersion("nested/ArcReel-0.40.0-arm64.dmg")).toBeNull();
  });

  it("keeps the latest 3 semver versions and never deletes feeds or other prefixes", () => {
    const keys = [
      "arcreel/latest-mac.yml",
      "arcreel/latest.yml",
      "arcreel/icon.ico",
      "arcreel/ArcReel-0.9.0-arm64.dmg",
      "arcreel/ArcReel-0.9.0-x64-setup.exe",
      "arcreel/ArcReel-0.10.0-arm64.dmg",
      "arcreel/ArcReel-0.10.0-arm64-mac.zip",
      "arcreel/ArcReel-0.10.0-arm64-mac.zip.blockmap",
      "arcreel/ArcReel-0.11.0-arm64.dmg",
      "arcreel/ArcReel-0.12.0-arm64.dmg",
      "arcreel/ArcReel-0.12.0-x64-setup.exe.blockmap",
      "other/ArcReel-0.1.0-arm64.dmg",
    ];
    const plan = planPrune(keys, { prefix: "arcreel/", keep: 3 });
    expect(plan.keepVersions).toEqual(["0.12.0", "0.11.0", "0.10.0"]);
    expect(plan.pruneVersions).toEqual(["0.9.0"]);
    expect(plan.deleteKeys).toEqual([
      "arcreel/ArcReel-0.9.0-arm64.dmg",
      "arcreel/ArcReel-0.9.0-x64-setup.exe",
    ]);
  });

  it("always protects versions referenced by current update feeds", () => {
    const dir = mkdtempSync(join(tmpdir(), "arcreel-prune-r2-"));
    try {
      writeFileSync(join(dir, "latest-mac.yml"), "version: 0.40.0\n");
      writeFileSync(join(dir, "latest.yml"), "version: '0.40.0'\n");
      const protectedVersions = extractVersionsFromReleaseDir(dir);
      expect(protectedVersions).toEqual(["0.40.0"]);

      const keys = [
        "arcreel/ArcReel-0.40.0-arm64.dmg",
        "arcreel/ArcReel-0.41.0-arm64.dmg",
        "arcreel/ArcReel-0.42.0-arm64.dmg",
        "arcreel/ArcReel-0.43.0-arm64.dmg",
      ];
      const plan = planPrune(keys, {
        prefix: "arcreel/",
        keep: 3,
        protectVersions: protectedVersions,
      });
      expect(plan.keepVersions).toEqual(["0.43.0", "0.42.0", "0.41.0", "0.40.0"]);
      expect(plan.deleteKeys).toEqual([]);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it("refuses empty prefix or invalid keep count", () => {
    expect(() => planPrune([], { prefix: "", keep: 3 })).toThrow(/empty/i);
    expect(() => planPrune([], { prefix: "/", keep: 3 })).toThrow(/empty/i);
    expect(() => planPrune([], { prefix: "arcreel/", keep: 0 })).toThrow(
      /Invalid keep/,
    );
    expect(() => planPrune([], { prefix: "arcreel/", keep: Number.NaN })).toThrow(
      /Invalid keep/,
    );
  });
});
