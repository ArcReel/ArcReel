import { describe, expect, it } from "vitest";

import type { FileViewEntry } from "@/types";

import { canDeleteFile, previewKind } from "./file-view-model";

describe("canDeleteFile", () => {
  const file = (role: FileViewEntry["role"], owner?: FileViewEntry["owner"]): FileViewEntry => ({
    name: "a.png",
    path: "a.png",
    type: "file",
    size: 1,
    modified_at: "2026-10-25T00:00:00+00:00",
    role,
    owner,
  });

  it("offers history versions and unreferenced files, not other roles or loose source files", () => {
    expect(canDeleteFile(file("history"))).toBe(true);
    expect(canDeleteFile(file("unreferenced"))).toBe(true);
    expect(canDeleteFile(file("unreferenced", { kind: "source" }))).toBe(false);
    expect(canDeleteFile(file("referenced"))).toBe(false);
    expect(canDeleteFile(file("memory"))).toBe(false);
  });

  it("hides delete for the current version snapshot", () => {
    expect(canDeleteFile({ ...file("history"), is_current: true })).toBe(false);
  });
});

it("rejects inherited object keys as preview extensions", () => {
  expect(previewKind("a.constructor")).toBeNull();
  expect(previewKind("a.__proto__")).toBeNull();
});
