import { expect, it, vi } from "vitest";
import { diffWords } from "./word-diff";

it("keeps the surrounding Chinese phrases and groups a replacement", () => {
  const prefix = "清晨，街道上站着一位".repeat(100);
  expect(diffWords(prefix + "年轻女孩。", prefix + "白发老人。", "zh")?.parts).toEqual([
    { kind: "same", text: prefix },
    { kind: "delete", text: "年轻女孩" },
    { kind: "insert", text: "白发老人" },
    { kind: "same", text: "。" },
  ]);
});

it("aligns repeated words between edits without losing whitespace or punctuation", () => {
  const before = "rain rain\nfalls  in the west!";
  const after = "snow rain\nfalls  in the east!";
  const diff = diffWords(before, after, "en")!;
  expect(diff.parts.filter(p => p.kind === "same").map(p => p.text)).toEqual([" rain\nfalls  in the ", "!"]);
  expect(diff.parts.filter(p => p.kind !== "insert").map(p => p.text).join("")).toBe(before);
  expect(diff.parts.filter(p => p.kind !== "delete").map(p => p.text).join("")).toBe(after);
});

it("counts the changed share of the longer text without counting spaces", () => {
  expect(diffWords("one two three four", "five six three seven", "en")?.changed).toBe(0.75);
  expect(diffWords("one two", "three four", "en")?.changed).toBe(1);
  expect(diffWords("one", "one two", "en")?.changed).toBe(0.5);
  expect(diffWords("one two", "one", "en")?.changed).toBe(0.5);
});

it("bounds the LCS matrix for unrelated long prompts", () => {
  expect(diffWords("first ".repeat(500), "second ".repeat(500), "en")).toBeNull();
});

it("preserves CJK, Cyrillic, Vietnamese and emoji without Intl.Segmenter", () => {
  vi.stubGlobal("Intl", { ...Intl, Segmenter: undefined });
  try {
    expect(diffWords("白猫 идёт 🌊", "黑猫 идёт 🌊", "zh")?.parts).toEqual([
      { kind: "delete", text: "白" }, { kind: "insert", text: "黑" }, { kind: "same", text: "猫 идёт 🌊" },
    ]);
    expect(diffWords("màu đỏ", "màu đen", "vi")?.parts[1]).toEqual({ kind: "delete", text: "đỏ" });
  } finally {
    vi.unstubAllGlobals();
  }
});
