import { Profiler } from "react";
import { replacePrompt } from "@/test/replacePrompt";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { API } from "@/api";
import { episodesApi } from "@/api/episodes";
import { ScriptEditCommandError } from "@/api/errors";
import type { EpisodeScriptSnapshot, ScriptRevision } from "@/api/types";
import { createDeferred } from "@/test/deferred";
import { useAssistantStore } from "@/stores/assistant-store";
import { useProjectsStore } from "@/stores/projects-store";
import { makeNarrationSegment } from "@/test/factories";
import type { AssistantSessionApi } from "@/hooks/useAssistantSession";
import { StudioAgentContext, StudioContext, type StudioContextValue } from "../studio-context";
import { type EpisodeScriptRead, shotFacts } from "../shots/episode-shots";
import { ScriptContext, useScriptManuscript } from "./useScriptManuscript";
import { ScriptEditor } from "./ScriptEditor";
import { ScriptOutlineInspector } from "./ScriptOutlineInspector";
import { SourcePaperReader } from "./SourcePaperReader";
import { extensionTier } from "./DialogueOverflowBanner";
import * as ManuscriptMod from "./manuscript";
import { linkParagraphs, references } from "./manuscript";
import { cachedReferences } from "./refCache";

const file = "episode_1.json";
const context = { openSession: vi.fn(), location: { project: "demo", stage: "script", episode: 1 }, openFocus: vi.fn() } as unknown as StudioContextValue;
const receipt = { success: true, revision: 4, before_revision: 3, affected_ids: ["E1S01"], script: file, episode: 1, problems: [] };
function snapshot(revision: number, novel_text: string): EpisodeScriptSnapshot {
  return { revision, script: { episode: 1, title: "开篇", content_mode: "narration", novel: { title: "雨", chapter: "一" },
    segments: [makeNarrationSegment({ novel_text })] } };
}

function Stage({ read }: { read: EpisodeScriptRead }) {
  const script = useScriptManuscript(1, read);
  return <ScriptContext.Provider value={script}><ScriptEditor /><ScriptOutlineInspector /></ScriptContext.Provider>;
}

function open(empty = false) {
  const shots = empty ? [] : ["E1S01", "E1S02"].map(segment_id =>
    shotFacts({ ...makeNarrationSegment({ segment_id }) }, "segments"));
  render(<StudioContext.Provider value={context}><StudioAgentContext.Provider value={agent}>
    <Stage read={{ kind: "segments", status: "ready", file, revision: 3, shots }} />
  </StudioAgentContext.Provider></StudioContext.Provider>);
}

beforeEach(() => {
  useProjectsStore.setState({ currentProjectName: "demo", currentProjectData: {
    title: "雨", style: "", content_mode: "narration", characters: {}, episodes: [
      { episode: 1, title: "开篇", script_file: file, script_status: "generated", source_origin: "own" },
    ],
  } });
  vi.spyOn(useProjectsStore.getState(), "refreshProject").mockResolvedValue("success");
  vi.spyOn(API, "getSystemConfig").mockResolvedValue({
    settings: {
      default_video_backend: "", default_image_backend: "",
      video_generate_audio: false,
      video_poll_timeout_seconds: 3600,
    },
    options: { image_backends: [], video_backends: [], text_backends: [] },
  });
  vi.spyOn(episodesApi, "estimateScriptTiming").mockResolvedValue({});
});

const agent = { sendMessage: vi.fn().mockResolvedValue(true), createNewSession: vi.fn() } as unknown as AssistantSessionApi;

afterEach(() => {
  useAssistantStore.setState(useAssistantStore.getInitialState(), true);
  vi.restoreAllMocks();
  useProjectsStore.setState({ currentProjectName: null, currentProjectData: null });
});

it("keeps other cards visible, preserves a conflicting draft and retries only its field against the reviewed revision", async () => {
  const submit = vi.spyOn(episodesApi, "editScriptBatch").mockRejectedValueOnce(new ScriptEditCommandError({
    ...receipt, success: false, revision: 7,
    problems: [{ code: "revision_conflict", operation_index: null, unit_id: null, reason: "", locations: [], action: "" }],
  })).mockResolvedValue(receipt);
  vi.spyOn(episodesApi, "getScript").mockResolvedValue(snapshot(7, "另一位作者的旁白"));
  open();
  const first = within(screen.getByRole("article", { name: "E1S01" }));
  const prompt = first.getByRole("combobox", { name: "分镜图提示词" });
  await replacePrompt(prompt, "我的画面");
  expect(screen.getByRole("article", { name: "E1S02" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  const adopt = await screen.findByRole("button", { name: /基于此版/ });
  expect(prompt).toHaveTextContent("我的画面");
  expect(submit.mock.calls[0][1].expected_revision).toBe(3);
  fireEvent.click(adopt);
  expect(first.getByDisplayValue("另一位作者的旁白")).toBeVisible();
  expect(prompt).toHaveTextContent("我的画面");
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  await waitFor(() => expect(submit).toHaveBeenLastCalledWith("demo", expect.objectContaining({
    expected_revision: 7, expected_script_file: file, operations: [{ op: "update", id: "E1S01", fields: { image_prompt: "我的画面" } }],
  })));
});

it("uses the shortest sufficient model tier, distinguishes exhausted tiers from missing capabilities", () => {
  expect(extensionTier(4.1, [8, 4, 6])).toBe(6);
  expect(extensionTier(6, [4, 6])).toBe(6);
  expect(extensionTier(8.2, [4, 8])).toBeNull();
  expect(extensionTier(3, [])).toBeNull();
  expect(extensionTier(4.1, null)).toBe(5);
});

it("focuses a rhythm bar's card and applies the speech estimate inline", async () => {
  vi.mocked(episodesApi.estimateScriptTiming).mockResolvedValue({ E1S02: 10 });
  open();
  const card = screen.getByRole("article", { name: "E1S02" });
  fireEvent.click(screen.getByRole("button", { name: /^E1S02/ }));
  expect(card).toHaveFocus();
  fireEvent.click(await within(card).findByRole("button", { name: "延长到 10 秒" }));
  expect(within(card).getByRole("spinbutton")).toHaveValue(10);
});

it("counts each highlighted occurrence, wraps search, and creates the first shot from a selection across marked paragraphs", async () => {
  const text = "🌧雨又下雨。\r\n\r\n雨停了。";
  vi.spyOn(episodesApi, "getEpisodeSource").mockResolvedValue({ text, source_kind: "novel", revision: "r1" });
  const submit = vi.spyOn(episodesApi, "editScriptBatch").mockResolvedValue(receipt);
  open(true);
  fireEvent.click(screen.getByRole("button", { name: "原文" }));
  fireEvent.change(await screen.findByRole("searchbox"), { target: { value: "雨" } });
  expect(screen.getAllByText("雨", { selector: "mark" })).toHaveLength(3);
  fireEvent.click(screen.getByRole("button", { name: "上一处" }));
  expect(screen.getByText("3 / 3")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "下一处" }));
  expect(screen.getByText("1 / 3")).toBeVisible();
  const marks = screen.getAllByText("雨", { selector: "mark" });
  const range = document.createRange();
  range.setStartBefore(marks[1]);
  range.setEndAfter(marks[2]);
  window.getSelection()!.removeAllRanges();
  window.getSelection()!.addRange(range);
  fireEvent(document, new Event("selectionchange"));
  fireEvent.click(screen.getByRole("button", { name: "填入 Agent 输入框" }));
  expect(context.openSession).toHaveBeenCalledWith("new");
  expect(useAssistantStore.getState().composerDrafts["demo:draft"].text).toBe(
    "请根据第 1 集原文拆分镜头，保留已写好的镜头。\n请只拆分以下选段：\n雨。\r\n\r\n雨",
  );
  expect(agent.sendMessage).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "用选段建镜" }));
  expect(screen.getByRole("textbox", { name: "旁白原文" })).toHaveValue("雨。\n\n雨");
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  await waitFor(() => expect(submit).toHaveBeenCalledWith("demo", expect.objectContaining({
    operations: [{ op: "insert_after", after_id: null, item: expect.objectContaining({ novel_text: "雨。\r\n\r\n雨", source_anchor: { start: 4, end: 11 } }) }],
  })));
});

it("links every paragraph crossed by a unique excerpt without guessing between duplicates", () => {
  const rows = linkParagraphs("雨。\n夜。\n雨。", [
    { scene_id: "A", source_text: "雨。" }, { scene_id: "B", source_text: "夜。\n雨。" },
  ], "scenes");
  expect(rows.map(p => p.shots)).toEqual([[], ["B"], ["B"]]);
});

it("links repeated passages by code point span and never retargets a deleted span", () => {
  const rows = linkParagraphs("🌧\n雨。\n夜。\n雨。", [
    { unit_id: "A", source_text: "雨。", source_anchor: { start: 2, end: 4 } },
    { unit_id: "B", source_text: "雨。", source_anchor: { start: 8, end: 10 } },
    { unit_id: "C", source_text: "夜。", source_anchor: { start: 0, end: 0 } },
    { unit_id: "D", source_text: "旧文", source_anchor: { start: 5, end: 9 } },
  ], "video_units");
  expect(rows.map(p => p.shots)).toEqual([[], ["A"], ["D"], ["B", "D"]]);
});

it("undoes the first batch written to an empty manuscript", async () => {
  const history: ScriptRevision[] = [{ number: 1, writing_base: 0, author: { kind: "creator" }, summary: "append",
    changed_ids: ["E1S01"], anchors: [], moved_ids: [], created_at: "2026-01-01T00:00:00Z" }];
  vi.spyOn(episodesApi, "getScriptHistory").mockResolvedValue({ ...snapshot(1, "开场"), history });
  const submit = vi.spyOn(episodesApi, "editScriptBatch").mockResolvedValue(receipt);
  open();
  fireEvent.click(screen.getByRole("button", { name: /修订历史/ }));
  await userEvent.click(await screen.findByRole("button", { name: "撤销第 1 版的改动" }));
  expect(submit).toHaveBeenCalledWith("demo", expect.objectContaining({
    expected_revision: 1, operations: [{ op: "undo", revision: 1 }],
  }));
});

it("shows both revisions and requires review against the latest before restoring an older script", async () => {
  const history: ScriptRevision[] = [2, 3].map(number => ({ number, author: { kind: "creator" }, summary: "update",
    changed_ids: ["E1S01"], anchors: [], moved_ids: [], created_at: "2026-01-01T00:00:00Z" }));
  vi.spyOn(episodesApi, "getScriptHistory").mockImplementation(async (_, __, revision) =>
    ({ ...snapshot(revision ?? 3, revision === 2 ? "旧版内容" : "新版内容"), history }));
  const submit = vi.spyOn(episodesApi, "editScriptBatch").mockResolvedValue(receipt);
  open();
  fireEvent.click(screen.getByRole("button", { name: "修订历史 #3" }));
  const drawer = within(await screen.findByRole("dialog"));
  expect(await drawer.findByText("旧版内容")).toBeVisible();
  expect(drawer.getByText("新版内容")).toBeVisible();
  const user = userEvent.setup();
  const compare = drawer.getByRole("combobox", { name: "对照版本" });
  compare.focus();
  await user.keyboard("{Enter}");
  expect(await screen.findByRole("option", { name: "#3" })).toBeVisible();
  await user.keyboard("{Home}{Enter}");
  expect(await drawer.findByText("两版镜头相同")).toBeVisible();
  await act(async () => fireEvent.click(drawer.getByRole("button", { name: /#2/ })));
  await act(async () => fireEvent.click(drawer.getByRole("button", { name: /#3/ })));
  await act(async () => fireEvent.click(drawer.getByRole("button", { name: /#2/ })));
  expect(episodesApi.getScriptHistory).toHaveBeenCalledTimes(2);
  expect(drawer.queryByRole("button", { name: /撤销第 2 版/ })).not.toBeInTheDocument();
  await act(async () => fireEvent.click(drawer.getByRole("button", { name: "恢复第 2 版" })));
  expect(submit).not.toHaveBeenCalled();
  await act(async () => fireEvent.click(drawer.getByRole("button", { name: "用第 2 版替换整稿" })));
  expect(submit).toHaveBeenCalledWith("demo", expect.objectContaining({ expected_revision: 3, operations: [{ op: "restore", revision: 2 }] }));
});

it("prefills a new episode draft without sending", async () => {
  open(true);
  fireEvent.click(await screen.findByRole("button", { name: "生成脚本" }));
  expect(context.openSession).toHaveBeenCalledWith("new");
  expect(useAssistantStore.getState().composerDrafts["demo:draft"]).toEqual({
    text: "请根据第 1 集原文拆分镜头，保留已写好的镜头。",
    references: [{ kind: "episode", episode_id: 1 }],
    title: "第 1 集拆分镜头",
  });
  expect(agent.sendMessage).not.toHaveBeenCalled();
});

it("prefills help for a script without source or story", async () => {
  useProjectsStore.setState({ currentProjectData: {
    title: "信箱", content_mode: "drama", style: "", characters: {},
    episodes: [{ episode: 1, title: "开篇", script_file: "", script_status: "none" }],
  } });
  open(true);
  fireEvent.click(screen.getByRole("button", { name: "让 Agent 协助" }));
  expect(context.openSession).toHaveBeenCalledWith("new");
  expect(useAssistantStore.getState().composerDrafts["demo:draft"]).toEqual({
    text: expect.stringContaining("整理第 1 集原文"),
    references: [{ kind: "episode", episode_id: 1 }],
    title: "第 1 集生成脚本",
  });
  expect(agent.sendMessage).not.toHaveBeenCalled();
});

it("uses the active project conversation for continuation and asks before replacing shots", async () => {
  useAssistantStore.setState({ currentSessionId: "current", sessions: [{ id: "current", episode_id: 1, status: "idle", project_name: "demo", title: "", created_at: "", updated_at: "" }] });
  const user = userEvent.setup();
  open();
  await user.click(screen.getByRole("button", { name: "更多操作" }));
  await user.click(await screen.findByRole("menuitem", { name: "继续写稿" }));
  const draft = () => useAssistantStore.getState().composerDrafts["demo:current"];
  expect(draft().text).toContain("保留已写好的镜头");
  expect(draft().references).toEqual([{ kind: "episode", episode_id: 1 }]);
  expect(draft().title).toBeUndefined();
  act(() => useAssistantStore.getState().setComposerDraft("demo:current", ""));
  await user.click(screen.getByRole("button", { name: "更多操作" }));
  await user.click(await screen.findByRole("menuitem", { name: "重做整集脚本" }));
  expect(draft().text).toContain("等我确认后再替换");
  expect(draft().references).toEqual([{ kind: "episode", episode_id: 1 }]);
  expect(agent.sendMessage).not.toHaveBeenCalled();
  expect(context.openSession).toHaveBeenCalledWith("current");
  expect(agent.createNewSession).not.toHaveBeenCalled();
});

it.each([null, 1])("continues the visible idea draft in its session (episode %s)", async episode_id => {
  useProjectsStore.setState({ currentProjectData: {
    title: "信箱", from_idea: true, content_mode: "drama", style: "", characters: {},
    episodes: [{ episode: 1, title: "开篇", script_file: "", script_status: "none" }],
  } });
  useAssistantStore.setState({ currentSessionId: "idea", sessions: [{ id: "idea", episode_id, status: "idle", project_name: "demo", title: "", created_at: "", updated_at: "" }], turns: [
    { type: "assistant", content: [{ type: "text", text: "她收到一封信。" }] },
  ] });
  useAssistantStore.setState({ sessionStatus: "running" });
  open(true);
  const start = screen.getByRole("button", { name: "生成脚本" });
  expect(start).toBeDisabled();
  act(() => useAssistantStore.setState({ sessionStatus: "idle" }));
  await act(async () => fireEvent.click(start));
  expect(agent.createNewSession).not.toHaveBeenCalled();
  expect(context.openSession).toHaveBeenCalledWith("idea");
  expect(useAssistantStore.getState().composerDrafts["demo:idea"]).toEqual({
    text: expect.stringContaining("整理第 1 集原文"),
    references: [{ kind: "episode", episode_id: 1 }],
  });
  expect(agent.sendMessage).not.toHaveBeenCalled();
});

it("pages old revisions separately from large shot changes", async () => {
  const history: ScriptRevision[] = Array.from({ length: 32 }, (_, i) => ({
    number: i + 1, author: { kind: "creator" }, summary: "batch", changed_ids: [], anchors: [],
    moved_ids: [], created_at: "2026-01-01T00:00:00Z",
  }));
  vi.spyOn(episodesApi, "getScriptHistory").mockImplementation(async (_, __, revision) => {
    const result = snapshot(revision ?? 32, "雨");
    if ("segments" in result.script) result.script.segments = revision ? [] :
      Array.from({ length: 32 }, (_, i) => makeNarrationSegment({ segment_id: "S" + (i + 1) }));
    return { ...result, history };
  });
  open();
  fireEvent.click(screen.getByRole("button", { name: /修订历史/ }));
  const drawer = within(await screen.findByRole("dialog"));
  const more = await drawer.findByRole("button", { name: "展开其余 2 镜" });
  expect(drawer.getByText("共 32 版")).toBeVisible();
  expect(drawer.queryByText("S32")).not.toBeInTheDocument();
  fireEvent.click(more);
  expect(drawer.getAllByText("S32").length).toBeGreaterThan(0);
  const timeline = within(drawer.getByRole("navigation"));
  expect(timeline.queryByText("#1")).not.toBeInTheDocument();
  fireEvent.click(timeline.getByRole("button", { name: "显示更早版本" }));
  expect(timeline.getByText("#1")).toBeVisible();
});

it("keeps a scene mention separate from inline dialogue on the next line", () => {
  expect(references({ text: '@[车站]\n<say who="小雨">你好</say>' }, "video_units", { 车站: "scene" }))
    .toEqual([{ type: "scene", name: "车站" }, { type: "character", name: "小雨" }]);
});

it("hides stale overflow on speech edits and restores cached timing after a failed estimate", async () => {
  const estimate = vi.mocked(episodesApi.estimateScriptTiming)
    .mockResolvedValueOnce({ E1S01: 10 }).mockRejectedValue(new Error("offline"));
  vi.useFakeTimers();
  await act(async () => { open(); });
  await act(() => vi.runOnlyPendingTimersAsync());
  const card = within(screen.getByRole("article", { name: "E1S01" }));
  const overflow = { name: "延长到 10 秒" };
  expect(card.getByRole("button", overflow)).toBeVisible();
  fireEvent.paste(card.getByRole("combobox", { name: "分镜图提示词" }), {
    clipboardData: { getData: (type: string) => type === "text/plain" ? "@[黄昏]" : "" },
  });
  expect(card.getByRole("button", overflow)).toBeVisible();
  const speech = card.getByRole("textbox", { name: "旁白原文" });
  fireEvent.change(speech, { target: { value: "短句" } });
  expect.soft(card.queryByRole("button", overflow)).not.toBeInTheDocument();
  await act(() => vi.runOnlyPendingTimersAsync());
  expect(estimate).toHaveBeenCalledTimes(2);
  fireEvent.change(speech, { target: { value: "旁白正文" } });
  expect(card.getByRole("button", overflow)).toBeVisible();
});

it("starts a new session while another episode is sending", async () => {
  useAssistantStore.setState({ currentSessionId: "other", sending: true, sessionStatus: "running",
    sessions: [{ id: "other", project_name: "demo", episode_id: 2, status: "running", title: "", created_at: "", updated_at: "" }] });
  open(true);
  fireEvent.click(await screen.findByRole("button", { name: "生成脚本" }));
  expect(agent.createNewSession).toHaveBeenCalledOnce();
  expect(context.openSession).toHaveBeenCalledWith("new");
  expect(useAssistantStore.getState().composerDrafts["demo:draft"].text).toContain("第 1 集原文");
  expect(agent.sendMessage).not.toHaveBeenCalled();
});

it("switches to the latest idle conversation for the episode when approval is pending", async () => {
  const base = { project_name: "demo", episode_id: 1, status: "idle" as const, title: "", created_at: "", updated_at: "2026-01-01" };
  useAssistantStore.setState({ currentSessionId: "waiting", sessions: [
    { ...base, id: "waiting", attention: "approval" },
    { ...base, id: "old" },
    { ...base, id: "latest", updated_at: "2026-01-02" },
    { ...base, id: "archived", updated_at: "2026-01-03", archived_readonly: true },
  ] });
  agent.switchSession = vi.fn(async id => { useAssistantStore.setState({ currentSessionId: id }); return true; });
  open(true);
  await userEvent.click(await screen.findByRole("button", { name: "生成脚本" }));
  expect(agent.switchSession).toHaveBeenCalledWith("latest");
  expect(context.openSession).toHaveBeenCalledWith("latest");
  expect(useAssistantStore.getState().composerDrafts["demo:latest"].text).toContain("第 1 集原文");
  expect(agent.sendMessage).not.toHaveBeenCalled();
});

it.each(["failed", "stale", "busy"])("abandons a %s session switch without touching either draft", async outcome => {
  const pending = createDeferred<boolean>();
  const store = useAssistantStore.getState();
  store.setComposerDraft("demo:other", "原稿");
  store.setComposerDraft("demo:target", "另一稿");
  useAssistantStore.setState({ currentSessionId: "other", sessions: [
    { id: "target", project_name: "demo", episode_id: 1, status: "idle", title: "", created_at: "", updated_at: "" },
  ] });
  agent.switchSession = vi.fn(() => pending.promise);
  open(true);
  const button = await screen.findByRole("button", { name: "生成脚本" });
  fireEvent.click(button);
  expect(button).toBeDisabled();
  await act(async () => {
    useAssistantStore.setState({ currentSessionId: outcome === "stale" ? "other" : "target",
      sessionStatus: outcome === "busy" ? "running" : "idle" });
    pending.resolve(outcome !== "failed");
  });
  expect(button).toBeEnabled();
  expect(context.openSession).not.toHaveBeenCalled();
  expect(agent.sendMessage).not.toHaveBeenCalled();
  expect(useAssistantStore.getState().composerDrafts).toEqual({
    "demo:other": { text: "原稿", references: [] }, "demo:target": { text: "另一稿", references: [] },
  });
});

it("disables the active rich-text prompt editor while save is in flight", async () => {
  let finishSave!: (value: typeof receipt) => void;
  vi.spyOn(episodesApi, "editScriptBatch").mockImplementation(
    () => new Promise(resolve => { finishSave = resolve; }),
  );
  open();
  const first = within(screen.getByRole("article", { name: "E1S01" }));
  await replacePrompt(first.getByRole("combobox", { name: "分镜图提示词" }), "新首帧");
  const richVideoPrompt = first.getByRole("textbox", { name: "视频提示词" });
  expect(richVideoPrompt).toHaveAttribute("contenteditable", "true");
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  await waitFor(() => expect(richVideoPrompt).toHaveAttribute("contenteditable", "false"));
  await act(async () => { finishSave(receipt); });
  await waitFor(() => expect(richVideoPrompt).toHaveAttribute("contenteditable", "true"));
});

it("saves a storyboard mention and its asset together on the script card", async () => {
  const user = userEvent.setup();
  const submit = vi.spyOn(episodesApi, "editScriptBatch").mockResolvedValue(receipt);
  useProjectsStore.setState(state => ({ currentProjectData: { ...state.currentProjectData!,
    scenes: { 码头: { description: "", scene_sheet: "pier.png" } },
    products: { 杯子: { description: "" } },
  } }));
  open();
  const card = within(screen.getByRole("article", { name: "E1S01" }));
  await replacePrompt(card.getByRole("combobox", { name: "分镜图提示词" }), "@");
  const option = await screen.findByRole("option", { name: "码头" });
  expect(screen.queryByRole("option", { name: "杯子" })).not.toBeInTheDocument();
  await user.click(option);
  await user.click(screen.getByRole("button", { name: "保存" }));
  expect(submit).toHaveBeenCalledWith("demo", expect.objectContaining({
    operations: [{ op: "update", id: "E1S01", fields: { image_prompt: "@[码头] ", scenes: ["码头"] } }],
  }));
});

it("lazily mounts card details inputs only when opened and saves edits made inside", async () => {
  const user = userEvent.setup();
  const submit = vi.spyOn(episodesApi, "editScriptBatch").mockResolvedValue(receipt);
  open();
  const card = within(screen.getByRole("article", { name: "E1S01" }));
  expect(card.queryByPlaceholderText("用逗号分隔名称")).not.toBeInTheDocument();
  await user.click(screen.getByRole("article", { name: "E1S01" }).querySelector("summary")!);
  const charInput = await card.findByLabelText("角色");
  fireEvent.change(charInput, { target: { value: "林晚舟, 阿青" } });
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  await waitFor(() => expect(submit).toHaveBeenCalledWith("demo", expect.objectContaining({
    operations: [{ op: "update", id: "E1S01", fields: { characters_in_segment: ["林晚舟", "阿青"] } }],
  })));
});

it("virtualizes large manuscripts and avoids recomputing references across all 300 cards per keystroke", async () => {
  const assetPerType = 200;
  const characters: Record<string, { description: string; voice_style: string }> = {};
  const scenes: Record<string, { description: string }> = {};
  const props: Record<string, { description: string }> = {};
  const sheetRows = [];
  for (let i = 1; i <= assetPerType; i++) {
    const c = `角色_${String(i).padStart(3, "0")}`;
    const s = `场景_${String(i).padStart(3, "0")}`;
    const p = `道具_${String(i).padStart(3, "0")}`;
    characters[c] = { description: `d${i}`, voice_style: "" };
    scenes[s] = { description: `d${i}` };
    props[p] = { description: `d${i}` };
    sheetRows.push(
      { unit_id: `character/${c}`, asset_type: "character" as const, name: c, derivative: null, status: "current" as const, stale_reason: null, keep_token: null, appearances: [], description_missing: false, image_to_image: false },
      { unit_id: `scene/${s}`, asset_type: "scene" as const, name: s, derivative: null, status: "current" as const, stale_reason: null, keep_token: null, appearances: [], description_missing: false, image_to_image: false },
      { unit_id: `prop/${p}`, asset_type: "prop" as const, name: p, derivative: null, status: "current" as const, stale_reason: null, keep_token: null, appearances: [], description_missing: false, image_to_image: false },
    );
  }
  useProjectsStore.setState({
    currentProjectName: "demo",
    currentProjectData: {
      title: "雨", style: "", content_mode: "narration", characters, scenes, props,
      episodes: [{ episode: 1, title: "开篇", script_file: file, script_status: "generated", source_origin: "own" }],
    },
  });
  vi.spyOn(API, "getAssetSheetStatus").mockResolvedValue({ assets: sheetRows });

  const shots = Array.from({ length: 300 }, (_, i) => {
    const id = `E1S${String(i + 1).padStart(3, "0")}`;
    const idx = String((i % assetPerType) + 1).padStart(3, "0");
    return shotFacts({ ...makeNarrationSegment({
      segment_id: id,
      novel_text: `第 ${i + 1} 镜旁白`,
      characters_in_segment: [`角色_${idx}`],
      scenes: [`场景_${idx}`],
      props: [`道具_${idx}`],
    }) }, "segments");
  });

  const refSpy = vi.spyOn(ManuscriptMod, "references");
  let profilerCommits = 0;
  render(
    <Profiler id="script-large" onRender={() => { profilerCommits += 1; }}>
      <StudioContext.Provider value={context}>
        <StudioAgentContext.Provider value={agent}>
          <Stage read={{ kind: "segments", status: "ready", file, revision: 3, shots }} />
        </StudioAgentContext.Provider>
      </StudioContext.Provider>
    </Profiler>,
  );

  // Only the visible window + overscan should be mounted (far fewer than 300).
  const mountedCards = document.querySelectorAll("[data-shot-id]");
  expect(mountedCards.length).toBeGreaterThan(0);
  expect(mountedCards.length).toBeLessThan(40);
  // Closed <details> should not mount hidden NamesInput fields.
  expect(document.querySelectorAll("details input")).toHaveLength(0);

  const firstTextarea = document.querySelector('[data-shot-id="E1S001"] textarea') as HTMLTextAreaElement;
  expect(firstTextarea).toBeTruthy();

  refSpy.mockClear();
  profilerCommits = 0;
  fireEvent.change(firstTextarea, { target: { value: firstTextarea.value + "甲" } });
  expect(refSpy.mock.calls.length).toBeLessThanOrEqual(2);
  expect(profilerCommits).toBeGreaterThan(0);

  refSpy.mockClear();
  fireEvent.change(firstTextarea, { target: { value: firstTextarea.value + "乙" } });
  expect(refSpy.mock.calls.length).toBeLessThanOrEqual(2);
});

it("virtualizes compare view paragraphs while preserving search jumps and cross-pane focus sync", async () => {
  const paragraphLines = Array.from({ length: 200 }, (_, i) =>
    i === 149 ? `第150段：独一无二的钟楼暗号。` : `第${i + 1}段：雨夜长街的普通叙述文本。`,
  );
  const fullText = paragraphLines.join("\n");
  vi.spyOn(episodesApi, "getEpisodeSource").mockResolvedValue({ text: fullText, source_kind: "novel", revision: "r1" });

  let offset = 0;
  const shots = Array.from({ length: 160 }, (_, i) => {
    const id = `E1S${String(i + 1).padStart(3, "0")}`;
    const line = paragraphLines[i];
    const start = offset;
    const end = offset + line.length;
    offset = end + 1;
    return shotFacts({ ...makeNarrationSegment({
      segment_id: id,
      novel_text: `镜 ${i + 1}`,
      source_anchor: { start, end },
    }) }, "segments");
  });

  render(
    <StudioContext.Provider value={context}>
      <StudioAgentContext.Provider value={agent}>
        <Stage read={{ kind: "segments", status: "ready", file, revision: 3, shots }} />
      </StudioAgentContext.Provider>
    </StudioContext.Provider>,
  );

  fireEvent.click(screen.getByRole("button", { name: "对照" }));
  await screen.findByRole("searchbox");

  // Both panes stay virtualized in compare view.
  expect(document.querySelectorAll("[data-shot-id]").length).toBeLessThan(40);
  expect(document.querySelectorAll("[data-par]").length).toBeLessThan(60);

  // Searching for text in distant paragraph #150 pins & mounts it with the highlight mark.
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "钟楼暗号" } });
  expect(screen.getByText("1 / 1")).toBeVisible();
  expect(document.querySelector('[data-par="149"] mark[aria-current="true"]')).toHaveTextContent("钟楼暗号");

  // Jumping to distant shot E1S150 via the pacing chart pins, mounts, and focuses its card.
  fireEvent.click(screen.getByRole("button", { name: "E1S150 · 8s" }));
  const card150 = screen.getByRole("article", { name: "E1S150" });
  expect(card150).toHaveFocus();

  // Clicking its ¶ 150 chip jumps to and focuses paragraph #150 in the source pane.
  fireEvent.click(within(card150).getByRole("button", { name: "¶ 150" }));
  expect(document.querySelector('[data-par="149"]')).toHaveFocus();
});

it("keeps a dirty focused card and its Tab neighbor mounted when scrolled far offscreen", async () => {
  const submit = vi.spyOn(episodesApi, "editScriptBatch").mockResolvedValue(receipt);
  const shots = Array.from({ length: 300 }, (_, i) =>
    shotFacts({ ...makeNarrationSegment({
      segment_id: `E1S${String(i + 1).padStart(3, "0")}`,
      novel_text: `镜 ${i + 1}`,
    }) }, "segments"),
  );
  render(
    <StudioContext.Provider value={context}>
      <StudioAgentContext.Provider value={agent}>
        <Stage read={{ kind: "segments", status: "ready", file, revision: 3, shots }} />
      </StudioAgentContext.Provider>
    </StudioContext.Provider>,
  );

  const card1Textarea = document.querySelector('[data-shot-id="E1S001"] textarea') as HTMLTextAreaElement;
  fireEvent.focus(card1Textarea);
  fireEvent.change(card1Textarea, { target: { value: "未保存的长旁白" } });

  // Simulate scrolling midway (~card #180) far away from card #1.
  const scroller = document.querySelector(".sb-manuscript")!.parentElement as HTMLDivElement;
  Object.defineProperty(scroller, "clientHeight", { value: 900, configurable: true });
  scroller.scrollTop = 40000;
  await act(async () => {
    fireEvent.scroll(scroller);
    await new Promise((r) => window.requestAnimationFrame(() => r(undefined)));
  });

  // Viewport window moved to mid-list, total DOM stayed virtualized, yet dirty E1S001 + neighbor E1S002 remain mounted.
  expect(document.querySelectorAll("[data-shot-id]").length).toBeLessThan(40);
  expect(document.querySelector('[data-shot-id="E1S182"]')).toBeTruthy();
  expect(document.querySelector('[data-shot-id="E1S001"] textarea')).toHaveValue("未保存的长旁白");
  expect(document.querySelector('[data-shot-id="E1S002"]')).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  await waitFor(() => expect(submit).toHaveBeenCalledWith("demo", expect.objectContaining({
    operations: [{ op: "update", id: "E1S001", fields: { novel_text: "未保存的长旁白" } }],
  })));
});

it("jumps cleanly from card #1 to card #300 and back across virtualized boundaries", () => {
  const shots = Array.from({ length: 300 }, (_, i) =>
    shotFacts({ ...makeNarrationSegment({
      segment_id: `E1S${String(i + 1).padStart(3, "0")}`,
      novel_text: `镜 ${i + 1}`,
    }) }, "segments"),
  );
  render(
    <StudioContext.Provider value={context}>
      <StudioAgentContext.Provider value={agent}>
        <Stage read={{ kind: "segments", status: "ready", file, revision: 3, shots }} />
      </StudioAgentContext.Provider>
    </StudioContext.Provider>,
  );

  // Jump to the far end (card #300): both E1S300 and its Shift+Tab neighbor E1S299 mount and E1S300 gets focus.
  fireEvent.click(screen.getByRole("button", { name: "E1S300 · 8s" }));
  const card300 = screen.getByRole("article", { name: "E1S300" });
  expect(card300).toHaveFocus();
  expect(document.querySelector('[data-shot-id="E1S299"]')).toBeTruthy();

  // Jump back to card #1.
  fireEvent.click(screen.getByRole("button", { name: "E1S001 · 8s" }));
  expect(screen.getByRole("article", { name: "E1S001" })).toHaveFocus();
});

it("invalidates cachedReferences when lookup changes on the same shot reference without thrashing", () => {
  const refSpy = vi.spyOn(ManuscriptMod, "references");
  const shot = { text: "@[林晚舟] 在车站等 @[阿青]" };
  const lookupA = { 林晚舟: "character" as const };
  const lookupB = { 林晚舟: "character" as const, 阿青: "character" as const };

  expect(cachedReferences(shot, "video_units", lookupA)).toEqual([{ type: "character", name: "林晚舟" }]);
  expect(cachedReferences(shot, "video_units", lookupB)).toEqual([
    { type: "character", name: "林晚舟" },
    { type: "character", name: "阿青" },
  ]);
  expect(refSpy).toHaveBeenCalledTimes(2);

  // Repeating either lookup hits its own cache slot with zero recomputation.
  expect(cachedReferences(shot, "video_units", lookupA)).toEqual([{ type: "character", name: "林晚舟" }]);
  expect(cachedReferences(shot, "video_units", lookupB)).toEqual([
    { type: "character", name: "林晚舟" },
    { type: "character", name: "阿青" },
  ]);
  expect(refSpy).toHaveBeenCalledTimes(2);
});

it("handles empty, single-card, and large-list transitions cleanly and falls back when ResizeObserver is unavailable", () => {
  const makeShots = (n: number) =>
    Array.from({ length: n }, (_, i) =>
      shotFacts({ ...makeNarrationSegment({ segment_id: `E1S${String(i + 1).padStart(3, "0")}` }) }, "segments"),
    );
  const wrap = (n: number) => (
    <StudioContext.Provider value={context}>
      <StudioAgentContext.Provider value={agent}>
        <Stage read={{ kind: "segments", status: "ready", file, revision: 3, shots: makeShots(n) }} />
      </StudioAgentContext.Provider>
    </StudioContext.Provider>
  );

  const { rerender, unmount } = render(wrap(0));
  expect(document.querySelectorAll("[data-shot-id]")).toHaveLength(0);

  rerender(wrap(1));
  expect(screen.getByRole("article", { name: "E1S001" })).toBeVisible();

  rerender(wrap(50));
  const virtualCount = document.querySelectorAll("[data-shot-id]").length;
  expect(virtualCount).toBeGreaterThan(0);
  expect(virtualCount).toBeLessThan(30);

  rerender(wrap(1));
  expect(document.querySelectorAll("[data-shot-id]")).toHaveLength(1);
  expect(screen.getByRole("article", { name: "E1S001" })).toBeVisible();

  rerender(wrap(0));
  expect(document.querySelectorAll("[data-shot-id]")).toHaveLength(0);
  unmount();

  // SourcePaperReader + useVirtualList must also work cleanly when ResizeObserver is absent.
  const originalResizeObserver = globalThis.ResizeObserver;
  vi.stubGlobal("ResizeObserver", undefined);
  try {
    const paragraphs = Array.from({ length: 80 }, (_, i) => ({
      offset: i * 10,
      text: `第${i + 1}段文本。`,
      shots: [] as string[],
    }));
    const fullText = paragraphs.map((p) => p.text).join("\n");
    render(<SourcePaperReader text={fullText} paragraphs={paragraphs} cutEnd={5} />);
    const renderedParagraphs = document.querySelectorAll("[data-par]").length;
    expect(renderedParagraphs).toBeGreaterThan(0);
    expect(renderedParagraphs).toBeLessThan(50);
  } finally {
    vi.stubGlobal("ResizeObserver", originalResizeObserver);
  }
});

it("commits rapid edits followed immediately by compare-view switch and save without stale outline targets", async () => {
  vi.spyOn(episodesApi, "getEpisodeSource").mockResolvedValue({ text: "第一段原文。", source_kind: "novel", revision: "r1" });
  const submit = vi.spyOn(episodesApi, "editScriptBatch").mockResolvedValue(receipt);
  open();

  const card1 = within(screen.getByRole("article", { name: "E1S01" }));
  fireEvent.change(card1.getByRole("spinbutton"), { target: { value: "12" } });
  fireEvent.change(card1.getByRole("textbox", { name: "旁白原文" }), { target: { value: "快改后的旁白" } });
  fireEvent.click(screen.getByRole("button", { name: "对照" }));
  expect(screen.getByRole("button", { name: "E1S01 · 12s" })).toBeVisible();

  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  await waitFor(() => expect(submit).toHaveBeenCalledWith("demo", expect.objectContaining({
    operations: [{ op: "update", id: "E1S01", fields: { duration_seconds: 12, novel_text: "快改后的旁白" } }],
  })));
});
