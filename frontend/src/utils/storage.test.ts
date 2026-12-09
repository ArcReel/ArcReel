import { describe, expect, it } from "vitest";
import { tryParseJson } from "./json";
import {
  safeLocalStorageGet,
  safeLocalStorageSet,
  safeSessionStorageGet,
  safeSessionStorageRemove,
  safeSessionStorageSet,
} from "./storage";

describe("storage and json utilities (zero-mock)", () => {
  it("reads and writes localStorage safely", () => {
    expect(safeLocalStorageGet("missing-key")).toBeNull();
    expect(safeLocalStorageSet("sample-key", "value-1")).toBe(true);
    expect(safeLocalStorageGet("sample-key")).toBe("value-1");
  });

  it("reads, writes, and removes sessionStorage safely", () => {
    expect(safeSessionStorageGet("session-key")).toBeNull();
    expect(safeSessionStorageSet("session-key", "v2")).toBe(true);
    expect(safeSessionStorageGet("session-key")).toBe("v2");
    expect(safeSessionStorageRemove("session-key")).toBe(true);
    expect(safeSessionStorageGet("session-key")).toBeNull();
  });

  it("parses valid JSON and returns { ok: false } for malformed inputs", () => {
    expect(tryParseJson('{"a":1}')).toEqual({ ok: true, value: { a: 1 } });
    expect(tryParseJson("null")).toEqual({ ok: true, value: null });
    expect(tryParseJson("[1,2]")).toEqual({ ok: true, value: [1, 2] });
    expect(tryParseJson("{broken")).toEqual({ ok: false });
    expect(tryParseJson("")).toEqual({ ok: false });
  });
});
