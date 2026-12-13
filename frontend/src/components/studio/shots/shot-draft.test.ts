import { beforeEach, describe, expect, it, vi } from "vitest";
import { episodesApi } from "@/api/episodes";
import { ScriptEditCommandError } from "@/api/errors";
import { editShotDraft, saveShotDraft, shotDraftKey, useShotDrafts, type ShotTarget } from "./shot-draft";

vi.mock("@/components/canvas/shared/refreshAfterWrite", () => ({ refreshAfterWrite: vi.fn(() => Promise.resolve()) }));

const target: ShotTarget = { project: "demo", episode: 1, file: "episode_1.json", kind: "segments", id: "E1S02" };
const original = { segment_id: "E1S02", novel_text: "旧文", duration_seconds: 4 };

function conflict(revision: number) {
  return new ScriptEditCommandError({
    success: false,
    script: target.file,
    episode: 1,
    before_revision: 3,
    revision,
    affected_ids: [],
    problems: [{ code: "revision_conflict", operation_index: 0, unit_id: null, episode: 1 }],
    changes: [{ revision, changed_ids: ["E1S02"] }],
  } as unknown as ConstructorParameters<typeof ScriptEditCommandError>[0]);
}

function latest(row: Record<string, unknown>) {
  return { script: { segments: [row] }, revision: 5 } as unknown as Awaited<ReturnType<typeof episodesApi.getScript>>;
}

describe("单镜草稿保存", () => {
  beforeEach(() => {
    useShotDrafts.setState({ drafts: {} });
    vi.restoreAllMocks();
  });

  it("别处的写入没碰到本次改的字段时，按最新修订重放同一组字段", async () => {
    editShotDraft(target, original, 3, { novel_text: "新文" });
    const edit = vi
      .spyOn(episodesApi, "editScriptBatch")
      .mockRejectedValueOnce(conflict(5))
      .mockResolvedValueOnce({ success: true } as Awaited<ReturnType<typeof episodesApi.editScriptBatch>>);
    // 胶片条排序或生成落盘改了修订，但这一镜的文案没变。
    vi.spyOn(episodesApi, "getScript").mockResolvedValue(latest({ ...original, video_model: "veo" }));

    await expect(saveShotDraft(target)).resolves.toBe(true);
    expect(edit.mock.calls.map(([, body]) => [body.expected_revision, body.operations])).toEqual([
      [3, [{ op: "update", id: "E1S02", fields: { novel_text: "新文" } }]],
      [5, [{ op: "update", id: "E1S02", fields: { novel_text: "新文" } }]],
    ]);
    expect(useShotDrafts.getState().drafts[shotDraftKey(target)]).toBeUndefined();
  });

  it("同一字段已被别处改过时不覆盖，保留草稿和现状待作者核对", async () => {
    editShotDraft(target, original, 3, { novel_text: "新文" });
    const edit = vi.spyOn(episodesApi, "editScriptBatch").mockRejectedValue(conflict(5));
    vi.spyOn(episodesApi, "getScript").mockResolvedValue(latest({ ...original, novel_text: "别人改的" }));

    await expect(saveShotDraft(target)).resolves.toBe(false);
    expect(edit).toHaveBeenCalledTimes(1);
    const draft = useShotDrafts.getState().drafts[shotDraftKey(target)];
    expect(draft?.patch).toEqual({ novel_text: "新文" });
    expect(draft?.conflict).toEqual({ revision: 5, current: { ...original, novel_text: "别人改的" } });
  });
});
