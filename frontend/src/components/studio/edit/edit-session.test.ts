import { describe, expect, it } from "vitest";
import type { EditTimelineSummary } from "@/types/edit-timeline";
import { clipSelectionKind, resolveTimeline } from "./edit-session";

const summary = (id: string, updated_at: string) => ({ id, updated_at }) as EditTimelineSummary;
const list = [summary("a", "2026-12-01T00:00:00Z"), summary("b", "2026-12-02T00:00:00Z")];

describe("resolveTimeline", () => {
  it("地址指向刚建、列表尚未包含的剪法时先等确认，不回落到别的剪法", () => {
    expect(resolveTimeline(list, "new", null)).toBeUndefined();
    expect(resolveTimeline([...list, summary("new", "2026-12-03T00:00:00Z")], "new", "new")?.id).toBe("new");
  });

  it("按该 id 重读后仍不存在才回落到最近修改的一条；没有地址时直接取最近修改", () => {
    expect(resolveTimeline(list, "gone", "gone")?.id).toBe("b");
    expect(resolveTimeline(list, null, null)?.id).toBe("b");
    expect(resolveTimeline([], "gone", "gone")).toBeNull();
  });
});

it("routes both historical music and new sound clips to the audio inspector", () => {
  expect(["b1", "a12", "c1"].map(clipSelectionKind)).toEqual(["audio", "audio", "clip"]);
});
