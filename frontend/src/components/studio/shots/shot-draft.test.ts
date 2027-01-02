import { beforeEach, describe, expect, it, vi } from "vitest";
import { API } from "@/api";
import { episodesApi } from "@/api/episodes";
import { ScriptEditCommandError } from "@/api/errors";
import { useProjectsStore } from "@/stores/projects-store";
import { createDeferred } from "@/test/deferred";
import { makeWorkspaceResponse } from "@/test/factories";
import { adoptLatest, editShotDraft, isShotDraftPending, reloadShotDraft, saveShotDraft, settleWrittenDraft, shotDraftKey, splitShotDraft, useShotDrafts, type ShotTarget } from "./shot-draft";

const target: ShotTarget = { project: "demo", episode: 1, file: "episode_1.json", kind: "segments", id: "E1S02" };
const original = { segment_id: "E1S02", novel_text: "旧文", note: "旧备注", duration_seconds: 4 };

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

function snapshot(row: Record<string, unknown>, revision = 5) {
  return { script: { episode: 1, segments: [row] }, revision } as unknown as Awaited<ReturnType<typeof episodesApi.getScript>>;
}

const workspace = makeWorkspaceResponse({
  title: "Demo", content_mode: "narration", style: "Anime", characters: {}, scenes: {}, props: {},
  episodes: [{ episode: 1, title: "第一集", script_file: target.file, script_status: "generated" }],
});

describe("单镜草稿保存", () => {
  beforeEach(() => {
    useShotDrafts.setState({ drafts: {} });
    vi.restoreAllMocks();
    useProjectsStore.setState(useProjectsStore.getInitialState(), true);
    vi.spyOn(API, "getWorkspace").mockResolvedValue(workspace);
  });

  it("单独保存拿到回执后仍需等待读回，刷新失败后重读不重复提交", async () => {
    vi.spyOn(API, "getScript").mockResolvedValueOnce(snapshot(original, 3)).mockResolvedValue(snapshot({ ...original, novel_text: "新文" }));
    const store = useProjectsStore.getState();
    store.setCurrentProject(target.project, workspace.project);
    await store.loadEpisodeScript(target.project, 1, target.file);
    const refresh = createDeferred<typeof workspace>();
    vi.mocked(API.getWorkspace).mockReturnValueOnce(refresh.promise);
    const edit = vi.spyOn(episodesApi, "editScriptBatch")
      .mockResolvedValue({ success: true, revision: 5 } as Awaited<ReturnType<typeof episodesApi.editScriptBatch>>);
    const pending = () => isShotDraftPending(useShotDrafts.getState().drafts[shotDraftKey(target)]);
    editShotDraft(target, original, 3, { novel_text: "新文" });
    const saving = saveShotDraft(target);
    await vi.waitFor(() => expect(API.getWorkspace).toHaveBeenCalled());
    expect(pending()).toBe(true);
    refresh.reject(new Error("503"));
    await expect(saving).resolves.toBe(false);
    expect(pending()).toBe(true);

    await expect(reloadShotDraft(target)).resolves.toBe(true);
    expect(useProjectsStore.getState().activeEpisodeScript.revision).toBe(5);
    expect(pending()).toBe(false);
    expect(edit).toHaveBeenCalledTimes(1);
  });

  it("拆镜读回前锁定全文，读到回执修订后保留新差异并允许再次保存", async () => {
    const shot = { ...target, kind: "video_units", id: "E1U4" } as const;
    const row = { unit_id: shot.id, text: "开门。转身。" };
    const key = shotDraftKey(shot);
    const draft = () => useShotDrafts.getState().drafts[key];
    const edit = vi.spyOn(episodesApi, "editScriptBatch").mockResolvedValue({
      success: true, revision: 5, before_revision: 3, affected_ids: [shot.id], script: shot.file, episode: 1, problems: [],
    });
    vi.mocked(API.getWorkspace).mockRejectedValueOnce(new Error("503"));
    await expect(splitShotDraft(shot, row, 3)).resolves.toBe(false);
    editShotDraft(shot, row, 3, { text: "改写全文" });
    expect(draft().patch).toEqual({});
    useShotDrafts.getState().put(key, { ...draft(), patch: { text: "敲门。" } });
    settleWrittenDraft(shot, 4);
    expect(isShotDraftPending(draft())).toBe(true);
    settleWrittenDraft(shot, 5);
    expect(isShotDraftPending(draft())).toBe(false);
    await expect(saveShotDraft(shot)).resolves.toBe(true);
    expect(edit.mock.calls[1][1]).toMatchObject({
      expected_revision: 5, operations: [{ op: "update", id: shot.id, fields: { text: "敲门。" } }],
    });
  });

  it("修订冲突时不换修订重提；采用最新版只提交自己与现状不同的字段，改回的字段不覆盖别人", async () => {
    editShotDraft(target, original, 3, { note: "临时" });
    editShotDraft(target, original, 3, { note: "旧备注" });
    expect(useShotDrafts.getState().drafts[shotDraftKey(target)]).toBeUndefined();
    editShotDraft(target, original, 3, { novel_text: "新文" });
    const edit = vi
      .spyOn(episodesApi, "editScriptBatch")
      .mockRejectedValueOnce(conflict(5))
      .mockResolvedValueOnce({ success: true, revision: 6 } as Awaited<ReturnType<typeof episodesApi.editScriptBatch>>);
    const current = { ...original, note: "别人补的备注", video_model: "veo" };
    vi.spyOn(episodesApi, "getScript").mockResolvedValue(snapshot(current));

    await expect(saveShotDraft(target)).resolves.toBe(false);
    adoptLatest(target);
    await expect(saveShotDraft(target)).resolves.toBe(true);
    expect(edit.mock.calls.map(([, body]) => [body.expected_revision, body.operations])).toEqual([
      [3, [{ op: "update", id: "E1S02", fields: { novel_text: "新文" } }]],
      [5, [{ op: "update", id: "E1S02", fields: { novel_text: "新文" } }]],
    ]);
    expect(useShotDrafts.getState().drafts[shotDraftKey(target)]).toBeUndefined();
  });

  it.each(["写入中", "刷新失败后"])("参考文稿在%s改回原文，下一次保存仍按回执修订提交这次改动", async (phase) => {
    const shot = { ...target, kind: "video_units", id: "E1U4" } as const;
    const row = { unit_id: shot.id, text: "@[Lin] 回头" };
    const edit = vi.spyOn(episodesApi, "editScriptBatch")
      .mockResolvedValueOnce({ success: true, revision: 5 } as Awaited<ReturnType<typeof episodesApi.editScriptBatch>>)
      .mockResolvedValueOnce({ success: true, revision: 6 } as Awaited<ReturnType<typeof episodesApi.editScriptBatch>>);
    editShotDraft(shot, row, 3, { text: "@[Lin/雨衣] 转身", duration_seconds: 5 });
    if (phase === "刷新失败后") vi.mocked(API.getWorkspace).mockRejectedValueOnce(new Error("503"));
    const saving = saveShotDraft(shot);
    if (phase === "刷新失败后") await saving;
    editShotDraft(shot, row, 3, { text: row.text });
    await expect(phase === "写入中" ? saving : reloadShotDraft(shot)).resolves.toBe(false);
    await expect(saveShotDraft(shot)).resolves.toBe(true);
    expect(edit.mock.calls[1][1]).toMatchObject({
      expected_revision: 5, operations: [{ op: "update", id: "E1U4", fields: { text: row.text } }],
    });
  });

  it("同一字段已被别处改过时不覆盖，保留草稿和现状待作者核对", async () => {
    editShotDraft(target, original, 3, { novel_text: "新文" });
    const edit = vi.spyOn(episodesApi, "editScriptBatch").mockRejectedValue(conflict(5));
    vi.spyOn(episodesApi, "getScript").mockResolvedValue(snapshot({ ...original, novel_text: "别人改的" }));

    await expect(saveShotDraft(target)).resolves.toBe(false);
    expect(edit).toHaveBeenCalledTimes(1);
    const draft = useShotDrafts.getState().drafts[shotDraftKey(target)];
    expect(draft?.patch).toEqual({ novel_text: "新文" });
    expect(draft?.sync).toMatchObject({ status: "conflict", revision: 5, current: { ...original, novel_text: "别人改的" } });
  });
});
