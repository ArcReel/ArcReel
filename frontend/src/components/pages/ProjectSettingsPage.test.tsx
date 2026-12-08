import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Router, Route } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import "@/i18n";
import { API, ApiRequestError } from "@/api";
import * as providerModels from "@/utils/providers/provider-models";
import { useAppStore } from "@/stores/app-store";
import { ProjectSettingsPage } from "@/components/pages/ProjectSettingsPage";
import { LeaveGuardProvider } from "@/components/shared/edit-unit/LeaveGuard";
import { createDeferred } from "@/test/deferred";
import { makeWorkspaceResponse } from "@/test/factories";
import type { ProjectData } from "@/types";

type WorkspaceResult = Awaited<ReturnType<typeof API.getWorkspace>>;
type UpdateResponse = Awaited<ReturnType<typeof API.updateProject>>;

const FAKE_CONFIG = {
  options: {
    video_backends: [],
    image_backends: [],
    text_backends: [],
    audio_backends: ["dashscope/qwen3-tts-flash"],
    provider_names: {},
  },
  settings: {
    default_video_backend: "",
    default_image_backend: "",
    default_text_backend: "",
    text_backend_simple: "",
    text_backend_complex: "",
  },
};

const FAKE_CONFIG_WITH_DEFAULTS = {
  options: {
    video_backends: ["gemini/veo-3"],
    image_backends: ["gemini/nano-banana"],
    text_backends: ["gemini/g25"],
    provider_names: { gemini: "Gemini" },
  },
  settings: {
    default_video_backend: "gemini/veo-3",
    default_image_backend: "gemini/nano-banana",
    default_text_backend: "gemini/g25",
    text_backend_simple: "gemini/g25",
    text_backend_complex: "gemini/g25",
  },
};

const FAKE_CANDIDATES = {
  image: {
    default: ["gemini/nano-banana"],
    buckets: { t2i: ["gemini/nano-banana"], i2i: ["gemini/nano-banana"] },
    filtered: {},
  },
  video: {
    default: ["gemini/veo-3"],
    buckets: { i2v: ["gemini/veo-3"], r2v: [] },
    filtered: {},
  },
  provider_names: {},
};

function mockConfig(config: object = FAKE_CONFIG) {
  vi.spyOn(API, "getSystemConfig").mockResolvedValue(config as Awaited<ReturnType<typeof API.getSystemConfig>>);
}

function mockProject(project: Record<string, unknown>) {
  const base = { title: "Demo", content_mode: "narration", style: "", episodes: [], characters: {}, clues: {}, ...project };
  vi.spyOn(API, "getWorkspace").mockResolvedValue(
    makeWorkspaceResponse(base as unknown as ProjectData) as unknown as WorkspaceResult,
  );
  return vi
    .spyOn(API, "updateProject")
    .mockImplementation(async (_name, patch) => ({ success: true, project: { ...base, ...patch } }) as UpdateResponse);
}

function renderAt(path: string) {
  const location = memoryLocation({ path, record: true });
  return {
    ...render(
      <Router hook={location.hook}>
        <LeaveGuardProvider>
          <Route path="/app/projects/:projectName/settings" component={ProjectSettingsPage} />
        </LeaveGuardProvider>
      </Router>,
    ),
    location,
  };
}

const saveButton = () => screen.getByRole("button", { name: "保存" });
const sidebar = () => screen.getByRole("navigation", { name: "项目设置" });

beforeEach(() => {
  useAppStore.setState(useAppStore.getInitialState(), true);
  vi.restoreAllMocks();
  mockConfig();
  vi.spyOn(API, "getModelCandidates").mockResolvedValue(
    FAKE_CANDIDATES as unknown as Awaited<ReturnType<typeof API.getModelCandidates>>,
  );
  vi.spyOn(providerModels, "getProviderModels").mockResolvedValue([]);
  vi.spyOn(providerModels, "getCustomProviderModels").mockResolvedValue([]);
  vi.spyOn(API, "getAgentProfileStatus").mockResolvedValue({ customized: false, customized_files: [] });
  vi.spyOn(API, "getAgentMemory").mockResolvedValue({
    path: "/projects/demo/.arcreel/memory",
    index: { exists: false, line_count: 0, byte_size: 0, over_limit: false },
    files: [],
  });
  vi.spyOn(API, "getNarrationDefaults").mockResolvedValue({
    audio_backend: "dashscope/qwen3-tts-flash",
    narration_voice: "Ethan",
    narration_speed: 1.2,
  });
  vi.spyOn(API, "getAutoBackends").mockResolvedValue({ t2i: null, i2i: null, i2v: null, r2v: null, text: null });
  vi.spyOn(API, "getTtsModelCapabilities").mockResolvedValue({ supports_speed: true, voices: [] });
});

describe("ProjectSettingsPage – 分页与一次保存", () => {
  it.each(["toString", "constructor"])("未知分页 %s 回退到基础", async (tab) => {
    mockProject({});
    renderAt(`/app/projects/demo/settings?tab=${tab}`);

    expect(await screen.findByRole("heading", { level: 2, name: "基础" })).toBeVisible();
    expect(within(sidebar()).getByRole("link", { name: "基础" })).toHaveAttribute("aria-current", "page");
  });

  it("没有 tab 参数时落在「基础」，侧栏分「项目」「Agent」两组", async () => {
    mockProject({});
    renderAt("/app/projects/demo/settings");

    expect(await screen.findByRole("heading", { level: 2, name: "基础" })).toBeInTheDocument();
    expect(within(sidebar()).getByRole("link", { name: "基础" })).toHaveAttribute("aria-current", "page");
    expect(within(sidebar()).getByRole("list", { name: "项目" })).toBeInTheDocument();
    expect(within(sidebar()).getByRole("list", { name: "Agent" })).toBeInTheDocument();
  });

  it("在表单分页之间切换不拦截、修改保留，侧栏标出有修改的分页；一次保存把字段与风格一起提交", async () => {
    const updateSpy = mockProject({ style_template_id: "live_premium_drama" });
    const { location } = renderAt("/app/projects/demo/settings?tab=basics");

    fireEvent.click(await screen.findByRole("radio", { name: /横屏 16:9/ }));
    fireEvent.click(within(sidebar()).getByRole("link", { name: /^风格/ }));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(location.history.at(-1)).toBe("/app/projects/demo/settings?tab=style");

    expect(screen.getByText("精品短剧")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "更换" }));
    const dialog = await screen.findByRole("dialog", { name: "更换风格" });
    fireEvent.click(within(dialog).getByRole("button", { name: /张艺谋/ }));
    fireEvent.click(within(dialog).getByRole("button", { name: "使用此风格" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByText("张艺谋风格")).toBeInTheDocument();
    expect(updateSpy).not.toHaveBeenCalled();

    expect(within(sidebar()).getByRole("link", { name: /^基础.*有未保存的修改/ })).toBeInTheDocument();
    expect(within(sidebar()).getByRole("link", { name: /^风格.*有未保存的修改/ })).toBeInTheDocument();
    expect(within(sidebar()).getByRole("link", { name: "模型" })).toBeInTheDocument();

    fireEvent.click(saveButton());
    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    expect(updateSpy).toHaveBeenCalledWith(
      "demo",
      expect.objectContaining({ aspect_ratio: "16:9", style_template_id: "live_zhang_yimou" }),
    );
    await waitFor(() => expect(within(sidebar()).getByRole("link", { name: "风格" })).toBeInTheDocument());
  });

  it("只改风格时 PATCH 只含风格字段，不覆盖别处保存的模型与基础设置", async () => {
    const updateSpy = mockProject({
      style_template_id: "live_premium_drama",
      aspect_ratio: "16:9",
      video_backend: "gemini/veo-3",
      default_text_backend: "gemini/g25",
      video_generate_audio: false,
      speech_rate_units_per_second: 4.5,
      model_settings: { "gemini/veo-3": { resolution: "1080p" } },
    });
    renderAt("/app/projects/demo/settings?tab=style");

    fireEvent.click(await screen.findByRole("button", { name: "更换" }));
    const dialog = await screen.findByRole("dialog", { name: "更换风格" });
    fireEvent.click(within(dialog).getByRole("button", { name: /张艺谋/ }));
    fireEvent.click(within(dialog).getByRole("button", { name: "使用此风格" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    fireEvent.click(saveButton());

    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    expect(updateSpy.mock.calls[0][1]).toEqual({ style_template_id: "live_zhang_yimou" });
  });

  it("project.json 里写坏的分辨率表项按未设置读入，不妨碍保存其他修改", async () => {
    const updateSpy = mockProject({
      model_settings: { "legacy/broken": null, "legacy/text": "1080p", "gemini/veo-3": { resolution: "1080p" } },
    });
    renderAt("/app/projects/demo/settings");

    fireEvent.click(await screen.findByRole("radio", { name: /横屏 16:9/ }));
    fireEvent.click(saveButton());

    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    expect(updateSpy.mock.calls[0][1]).toEqual({ aspect_ratio: "16:9" });
  });

  it("有未保存修改时切到 Agent 组的分页会拦截，放弃修改后再切过去", async () => {
    const updateSpy = mockProject({});
    const { location } = renderAt("/app/projects/demo/settings");

    fireEvent.click(await screen.findByRole("radio", { name: /横屏 16:9/ }));
    fireEvent.click(within(sidebar()).getByRole("link", { name: "项目记忆" }));

    const dialog = await screen.findByRole("alertdialog", { name: "有未保存的修改" });
    expect(location.history.at(-1)).toBe("/app/projects/demo/settings");
    fireEvent.click(within(dialog).getByRole("button", { name: "放弃修改" }));

    await waitFor(() => expect(location.history.at(-1)).toBe("/app/projects/demo/settings?tab=memory"));
    expect(await screen.findByRole("heading", { name: "新建记忆文件" })).toBeInTheDocument();
    expect(API.getAgentMemory).toHaveBeenCalledWith({ level: "project", projectName: "demo" }, expect.anything());
    expect(screen.queryByRole("button", { name: "保存" })).not.toBeInTheDocument();
    expect(updateSpy).not.toHaveBeenCalled();
  });

  it("返回项目前拦截未保存的修改，保存并离开会同时保存设置与风格", async () => {
    const updateSpy = mockProject({ style_template_id: "live_premium_drama" });
    const { location } = renderAt("/app/projects/demo/settings?tab=style");

    fireEvent.click(await screen.findByRole("button", { name: "清除风格" }));
    expect(screen.getByText("未设置风格")).toBeInTheDocument();
    fireEvent.click(within(sidebar()).getByRole("link", { name: /^基础/ }));
    fireEvent.click(await screen.findByRole("radio", { name: /横屏 16:9/ }));
    fireEvent.click(screen.getByRole("button", { name: "返回" }));

    const dialog = await screen.findByRole("alertdialog", { name: "有未保存的修改" });
    fireEvent.click(within(dialog).getByRole("button", { name: "保存并离开" }));

    await waitFor(() => expect(location.history.at(-1)).toBe("/app/projects/demo"));
    expect(updateSpy).toHaveBeenCalledTimes(1);
    expect(updateSpy).toHaveBeenCalledWith(
      "demo",
      expect.objectContaining({ aspect_ratio: "16:9", style_template_id: null, clear_style_image: true }),
    );
  });

  it("项目记忆的未保存修改在返回项目或切到表单分页时被拦截，保存并离开先保存记忆文件", async () => {
    mockProject({});
    vi.spyOn(API, "getAgentMemory").mockResolvedValue({
      path: "/projects/demo/.arcreel/memory",
      index: { exists: true, line_count: 1, byte_size: 30, over_limit: false },
      files: [],
    });
    vi.spyOn(API, "getAgentMemoryFile").mockResolvedValue("- [画幅](aspect.md)\n");
    const saveFile = vi.spyOn(API, "saveAgentMemoryFile").mockResolvedValue({ name: "MEMORY.md" });
    const { location } = renderAt("/app/projects/demo/settings?tab=memory");

    fireEvent.change(await screen.findByRole("textbox", { name: "MEMORY.md" }), { target: { value: "- 新条目\n" } });

    fireEvent.click(within(sidebar()).getByRole("link", { name: "基础" }));
    const switching = await screen.findByRole("alertdialog", { name: "「MEMORY.md」有未保存的修改" });
    fireEvent.click(within(switching).getByRole("button", { name: "继续编辑" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(location.history.at(-1)).toBe("/app/projects/demo/settings?tab=memory");
    expect(screen.getByRole("textbox", { name: "MEMORY.md" })).toHaveValue("- 新条目\n");

    fireEvent.click(screen.getByRole("button", { name: "返回" }));
    const leaving = await screen.findByRole("alertdialog", { name: "「MEMORY.md」有未保存的修改" });
    fireEvent.click(within(leaving).getByRole("button", { name: "保存并离开" }));

    await waitFor(() => expect(location.history.at(-1)).toBe("/app/projects/demo"));
    expect(saveFile).toHaveBeenCalledWith({ level: "project", projectName: "demo" }, "MEMORY.md", "- 新条目\n");
  });

  it.each([
    [new TypeError("Failed to fetch"), "其他修改已保存，风格参考图上传失败。再次保存会重新上传。"],
    [new ApiRequestError("Bad Gateway", undefined, 502), "其他修改已保存，风格参考图上传失败。再次保存会重新上传。"],
    [new ApiRequestError("视觉模型不可用。", undefined, 422), "其他修改已保存，风格参考图上传失败：视觉模型不可用。再次保存会重新上传。"],
  ])("项目 PATCH 后上传失败（%s），显示重试提示并在再次保存时上传原文件", async (error, message) => {
    const updateSpy = mockProject({ style_template_id: "live_premium_drama" });
    const uploadSpy = vi.spyOn(API, "uploadStyleImage")
      .mockRejectedValueOnce(error)
      .mockResolvedValueOnce({ success: true, style_image: "style_reference.png", style_description: "水墨", url: "/style_reference.png" });
    const user = userEvent.setup();
    renderAt("/app/projects/demo/settings?tab=style");

    await user.click(await screen.findByRole("button", { name: "更换" }));
    const dialog = await screen.findByRole("dialog", { name: "更换风格" });
    await user.click(within(dialog).getByRole("tab", { name: /自定义/ }));
    const file = new File(["png"], "ref.png", { type: "image/png" });
    await user.upload(dialog.querySelector<HTMLInputElement>('input[type="file"]')!, file);
    await user.click(within(dialog).getByRole("button", { name: "使用此风格" }));
    expect(await screen.findByText("自定义风格")).toBeInTheDocument();

    await user.click(saveButton());
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(updateSpy).toHaveBeenCalledTimes(1);
    expect(updateSpy.mock.calls[0][1]).not.toHaveProperty("style_template_id");
    expect(uploadSpy).toHaveBeenCalledWith("demo", file);
    expect(updateSpy.mock.invocationCallOrder[0]).toBeLessThan(uploadSpy.mock.invocationCallOrder[0]);
    expect(within(sidebar()).getByRole("link", { name: /^风格.*有未保存的修改/ })).toBeInTheDocument();

    await user.click(saveButton());
    expect(await screen.findByText("水墨")).toBeInTheDocument();
    expect(uploadSpy).toHaveBeenNthCalledWith(2, "demo", file);
    expect(within(sidebar()).getByRole("link", { name: "风格" })).toBeInTheDocument();
  });

  it("参考图上传失败后放弃修改，回到 PATCH 已写入的内容，而不是保存前的旧值", async () => {
    const updateSpy = mockProject({ style_template_id: "live_premium_drama", aspect_ratio: "9:16" });
    vi.spyOn(API, "uploadStyleImage").mockRejectedValue(new Error("视觉模型不可用"));
    const user = userEvent.setup();
    renderAt("/app/projects/demo/settings?tab=basics");

    await user.click(await screen.findByRole("radio", { name: /横屏 16:9/ }));
    await user.click(within(sidebar()).getByRole("link", { name: /^风格/ }));
    await user.click(screen.getByRole("button", { name: "更换" }));
    const dialog = await screen.findByRole("dialog", { name: "更换风格" });
    await user.click(within(dialog).getByRole("tab", { name: /自定义/ }));
    await user.upload(dialog.querySelector<HTMLInputElement>('input[type="file"]')!, new File(["png"], "ref.png", { type: "image/png" }));
    await user.click(within(dialog).getByRole("button", { name: "使用此风格" }));
    await user.click(await screen.findByRole("button", { name: "保存" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/其他修改已保存/);
    expect(within(sidebar()).queryByRole("link", { name: /^基础.*有未保存的修改/ })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "放弃修改" }));
    expect(screen.getByText("精品短剧")).toBeInTheDocument();
    await user.click(within(sidebar()).getByRole("link", { name: /^基础/ }));
    expect(screen.getByRole("radio", { name: /横屏 16:9/ })).toBeChecked();
    expect(updateSpy).toHaveBeenCalledTimes(1);
  });

  it("已保存参考图的地址带项目详情里的资产指纹，只改其他设置的保存不换掉这个版本", async () => {
    const updateSpy = mockProject({ style_image: "style_reference.png", style_description: "水墨", aspect_ratio: "9:16" });
    vi.mocked(API.getWorkspace).mockResolvedValue(
      makeWorkspaceResponse(
        { title: "Demo", content_mode: "narration", style: "", episodes: [], characters: {}, style_image: "style_reference.png", style_description: "水墨" } as unknown as ProjectData,
        { "style_reference.png": 1712345678901 },
      ),
    );
    const user = userEvent.setup();
    const { container } = renderAt("/app/projects/demo/settings?tab=style");

    expect(await screen.findByText("自定义风格")).toBeInTheDocument();
    const preview = () => container.querySelector<HTMLImageElement>('img[src*="style_reference.png"]')?.getAttribute("src");
    expect(preview()).toBe("/api/v1/files/demo/style_reference.png?v=1712345678901");

    await user.click(within(sidebar()).getByRole("link", { name: /^基础/ }));
    await user.click(await screen.findByRole("radio", { name: /横屏 16:9/ }));
    await user.click(saveButton());
    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    await user.click(within(sidebar()).getByRole("link", { name: /^风格/ }));
    expect(await screen.findByText("自定义风格")).toBeInTheDocument();
    expect(preview()).toBe("/api/v1/files/demo/style_reference.png?v=1712345678901");
    expect(within(sidebar()).queryByRole("link", { name: /有未保存的修改/ })).not.toBeInTheDocument();
  });

  it("字段校验未通过时保存与「保存并离开」都不提交，指出所在分页并留在原处", async () => {
    const updateSpy = mockProject({ content_mode: "ad", generation_mode: "storyboard", target_duration: 30 });
    const { location } = renderAt("/app/projects/demo/settings");

    const group = await screen.findByRole("radiogroup", { name: "目标总时长" });
    await waitFor(() => expect(within(group).getByRole("radio", { name: "30 秒" })).toBeChecked());
    fireEvent.click(within(group).getByRole("radio", { name: "自定义" }));
    fireEvent.click(within(sidebar()).getByRole("link", { name: /^模型/ }));
    fireEvent.click(saveButton());
    expect(await screen.findByText(/「基础」中有字段未通过校验/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "返回" }));
    fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "保存并离开" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(location.history.at(-1)).toBe("/app/projects/demo/settings?tab=models");
    expect(updateSpy).not.toHaveBeenCalled();
  });
});

describe("ProjectSettingsPage – 模型分页的覆盖来源", () => {
  beforeEach(() => mockConfig(FAKE_CONFIG_WITH_DEFAULTS));

  it("覆盖计数、通道徽章随恢复操作实时变化", async () => {
    mockProject({
      video_backend: "gemini/veo-3",
      video_generate_audio: false,
      default_text_backend: "gemini/g25",
    });
    renderAt("/app/projects/demo/settings?tab=models");

    expect(await screen.findByText("本项目覆盖了 3 项全局默认，其余跟随全局。")).toBeInTheDocument();
    expect(within(sidebar()).getByRole("link", { name: /^模型3 项覆盖$/ })).toBeInTheDocument();
    expect(screen.getByText("跟随全局 · nano-banana")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "文本模型：恢复全局" }));
    expect(screen.getByText("本项目覆盖了 2 项全局默认，其余跟随全局。")).toBeInTheDocument();
    expect(screen.getByText("跟随全局 · g25")).toBeInTheDocument();
    expect(within(sidebar()).getByRole("link", { name: /^模型2 项覆盖.*有未保存的修改/ })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "全部恢复为全局默认" }));
    expect(screen.getByText("各通道都跟随全局默认。")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /恢复全局/ })).not.toBeInTheDocument();
    expect(screen.getByText("跟随全局 · veo-3")).toBeInTheDocument();
  });

  it("全局也未指定模型时显示自动选中的模型", async () => {
    mockConfig();
    mockProject({});
    vi.spyOn(API, "getAutoBackends").mockResolvedValue({
      t2i: "gemini/nano-banana",
      i2i: "gemini/nano-banana",
      i2v: "gemini/veo-3",
      r2v: "gemini/veo-3",
      text: null,
    });
    renderAt("/app/projects/demo/settings?tab=models");

    expect(await screen.findByText("跟随全局 · 自动选择（当前：veo-3）")).toBeInTheDocument();
    expect(screen.getByText("跟随全局 · 自动选择（当前：nano-banana）")).toBeInTheDocument();
    expect(screen.getByText("跟随全局 · 自动选择（没有可用的供应商）")).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: /^默认视频模型$/ })).toHaveTextContent(/自动选择（当前：.*veo-3）/);
  });

  it("读不到自动选择结果时只显示自动选择", async () => {
    mockConfig();
    mockProject({});
    vi.spyOn(API, "getAutoBackends").mockRejectedValue(new Error("boom"));
    renderAt("/app/projects/demo/settings?tab=models");

    expect(await screen.findAllByText("跟随全局 · 自动选择")).toHaveLength(3);
  });

  it("项目没有覆盖时，默认模型下拉显示跟随的全局默认模型", async () => {
    mockProject({});
    renderAt("/app/projects/demo/settings?tab=models");

    const imageTrigger = await screen.findByRole("combobox", { name: /^默认图片模型$/ });
    expect(imageTrigger).toHaveTextContent(/跟随全局默认/);
    expect(imageTrigger).toHaveTextContent(/nano-banana/);
  });

  it("读取细分项覆盖，恢复全局时只写回被清除的细分项", async () => {
    const updateSpy = mockProject({ video_provider_i2v: "gemini/veo-3", default_text_backend: "gemini/g25" });
    renderAt("/app/projects/demo/settings?tab=models");

    const i2v = await screen.findByRole("combobox", { name: /^图生视频$/ });
    expect(i2v).toHaveTextContent(/veo-3/);
    fireEvent.click(screen.getByRole("button", { name: "视频模型：恢复全局" }));
    fireEvent.click(saveButton());

    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    expect(updateSpy.mock.calls[0][1]).toEqual({ video_provider_i2v: null });
  });
});

describe("ProjectSettingsPage – model_settings resolution", () => {
  const RESOLUTION_PROVIDERS = [
    {
      id: "gemini",
      display_name: "Gemini",
      description: "",
      status: "ready",
      media_types: ["video", "image"],
      capabilities: [],
      credential_count: 0,
      models: {
        "veo-3": {
          display_name: "Veo 3",
          media_type: "video",
          capabilities: [],
          default: true,
          supported_durations: [5, 8],
          resolutions: ["720p", "1080p"],
          qualities: [],
          audio_track: "controllable",
          reference_route_audio_track: "controllable",
          voice_consistency: "soft",
        },
        "nano-banana": {
          display_name: "Nano Banana",
          media_type: "image",
          capabilities: [],
          default: true,
          supported_durations: [],
          resolutions: ["720p", "1080p"],
          qualities: [],
          audio_track: "always_off",
          reference_route_audio_track: "always_off",
          voice_consistency: "none",
        },
      },
    },
  ] as Awaited<ReturnType<typeof providerModels.getProviderModels>>;

  beforeEach(() => mockConfig(FAKE_CONFIG_WITH_DEFAULTS));

  it.each([false, true])("keeps bucket resolution edits consistent through save (shared model: %s)", async (sharedModel) => {
    vi.spyOn(providerModels, "getProviderModels").mockResolvedValue([
      ...["gemini", "ark"].map((id) => ({
        id, display_name: id, description: "", status: "ready", media_types: ["video"],
        capabilities: [], credential_count: 0,
        models: { [id === "gemini" ? "veo-3" : "seedance"]: {
          display_name: id, media_type: "video", capabilities: [], default: true,
          supported_durations: [8], resolutions: ["720p", "1080p"], qualities: [],
          audio_track: "controllable", reference_route_audio_track: "controllable", voice_consistency: "soft",
        } },
      })),
    ] as Awaited<ReturnType<typeof providerModels.getProviderModels>>);
    const updateSpy = mockProject({
      generation_mode: "reference_video",
      video_provider_i2v: "gemini/veo-3",
      video_provider_r2v: sharedModel ? "gemini/veo-3" : "ark/seedance",
      model_settings: {
        "gemini/veo-3": { resolution: "720p" },
        "ark/seedance": { resolution: "1080p" },
      },
    });
    const user = userEvent.setup();
    renderAt("/app/projects/demo/settings?tab=models");
    const i2v = await screen.findByRole("combobox", { name: /图生视频.*分辨率/ });
    const r2v = screen.getByRole("combobox", { name: /参考生视频.*分辨率/ });
    const pick = async (trigger: HTMLElement, value: string) => {
      await user.click(trigger);
      await user.click(await screen.findByRole("option", { name: value }));
    };
    expect(i2v).toHaveTextContent("720p");
    expect(r2v).toHaveTextContent(sharedModel ? "720p" : "1080p");
    await pick(i2v, "1080p");
    expect(i2v).toHaveTextContent("1080p");
    expect(r2v).toHaveTextContent("1080p");
    await pick(r2v, "720p");
    expect(i2v).toHaveTextContent(sharedModel ? "720p" : "1080p");
    expect(r2v).toHaveTextContent("720p");
    fireEvent.click(within(sidebar()).getByRole("link", { name: /^基础/ }));
    fireEvent.click(await screen.findByRole("radio", { name: /横屏 16:9/ }));
    fireEvent.click(saveButton());
    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    expect(updateSpy.mock.calls[0][1].model_settings).toEqual(
      sharedModel
        ? undefined
        : {
            "gemini/veo-3": { resolution: "1080p" },
            "ark/seedance": { resolution: "720p" },
            "gemini/nano-banana": { resolution: null },
          },
    );
  });

  it("loads existing model_settings resolution into video/image pickers", async () => {
    vi.spyOn(providerModels, "getProviderModels").mockResolvedValue(RESOLUTION_PROVIDERS);
    mockProject({
      video_backend: "gemini/veo-3",
      image_provider_t2i: "gemini/nano-banana",
      image_provider_i2i: "gemini/nano-banana",
      model_settings: {
        "gemini/veo-3": { resolution: "1080p" },
        "gemini/nano-banana": { resolution: "720p" },
      },
    });

    renderAt("/app/projects/demo/settings?tab=models");

    await waitFor(() => {
      const shown = screen.getAllByRole("combobox", { name: /分辨率/ }).map((el) => el.textContent ?? "");
      expect(shown.some((text) => text.includes("1080p"))).toBe(true);
      expect(shown.some((text) => text.includes("720p"))).toBe(true);
    });
  });

  it("reads and writes the image resolution under the executing text-to-image model", async () => {
    const updateSpy = mockProject({
      video_backend: "gemini/veo-3",
      default_image_backend: "gemini/nano-banana",
      image_provider_t2i: "openai/gpt-image",
      model_settings: {
        "gemini/nano-banana": { resolution: "1080p" },
        "openai/gpt-image": { resolution: "720p" },
      },
    });
    vi.spyOn(providerModels, "getProviderModels").mockResolvedValue([
      ...RESOLUTION_PROVIDERS,
      {
        id: "openai", display_name: "OpenAI", description: "", status: "ready", media_types: ["image"],
        capabilities: [], credential_count: 0,
        models: { "gpt-image": {
          display_name: "GPT Image", media_type: "image", capabilities: [], default: true,
          supported_durations: [], resolutions: ["720p", "1080p"],
          audio_track: "always_off", reference_route_audio_track: "always_off", voice_consistency: "none",
        } },
      },
    ] as Awaited<ReturnType<typeof providerModels.getProviderModels>>);
    const user = userEvent.setup();
    renderAt("/app/projects/demo/settings?tab=models");

    const imageResolution = await screen.findByRole("combobox", { name: "文生图 · 分辨率" });
    expect(screen.getByRole("combobox", { name: "图生图 · 分辨率" })).toHaveTextContent("1080p");
    expect(imageResolution).toHaveTextContent("720p");
    await user.click(imageResolution);
    await user.click(await screen.findByRole("option", { name: "1080p" }));
    fireEvent.click(saveButton());

    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    expect(updateSpy.mock.calls[0][1]).toEqual({
      model_settings: expect.objectContaining({
        "openai/gpt-image": { resolution: "1080p" },
        "gemini/nano-banana": { resolution: "1080p" },
      }),
    });
  });

  it("saves and restores independent resolutions for different executing t2i and i2i models while preserving quality", async () => {
    let persisted: Record<string, unknown> = {
      title: "Demo",
      episodes: [],
      characters: {},
      clues: {},
      video_backend: "gemini/veo-3",
      default_image_backend: "gemini/nano-banana",
      image_provider_i2i: "openai/gpt-image-2",
      model_settings: {
        "gemini/nano-banana": { resolution: "4K" },
        "openai/gpt-image-2": { resolution: "1K", quality: "low" },
      },
    };
    vi.spyOn(API, "getWorkspace").mockImplementation(
      async () => makeWorkspaceResponse(persisted as unknown as ProjectData) as unknown as WorkspaceResult,
    );
    const updateSpy = vi.spyOn(API, "updateProject").mockImplementation(async (_name, patch) => {
      persisted = { ...persisted, ...patch };
      return { success: true, project: persisted } as unknown as UpdateResponse;
    });
    vi.spyOn(providerModels, "getProviderModels").mockResolvedValue([
      {
        ...RESOLUTION_PROVIDERS[0],
        models: {
          ...RESOLUTION_PROVIDERS[0].models,
          "nano-banana": { ...RESOLUTION_PROVIDERS[0].models["nano-banana"], resolutions: ["1K", "2K", "4K"] },
        },
      },
      {
        id: "openai",
        display_name: "OpenAI",
        description: "",
        status: "ready",
        media_types: ["image"],
        capabilities: [],
        credential_count: 0,
        models: {
          "gpt-image-2": {
            display_name: "GPT Image 2",
            media_type: "image",
            capabilities: [],
            default: true,
            supported_durations: [],
            resolutions: ["1K", "2K"],
            qualities: ["low", "medium", "high"],
            audio_track: "always_off",
            reference_route_audio_track: "always_off",
            voice_consistency: "none",
          },
        },
      },
    ] as Awaited<ReturnType<typeof providerModels.getProviderModels>>);

    const user = userEvent.setup();
    const first = renderAt("/app/projects/demo/settings?tab=models");

    const t2iPicker = await screen.findByRole("combobox", { name: "文生图 · 分辨率" });
    const i2iPicker = screen.getByRole("combobox", { name: "图生图 · 分辨率" });
    expect(t2iPicker).toHaveTextContent("4K");
    expect(i2iPicker).toHaveTextContent("1K");

    await user.click(i2iPicker);
    expect(screen.queryByRole("option", { name: "4K" })).not.toBeInTheDocument();
    await user.click(await screen.findByRole("option", { name: "2K" }));
    fireEvent.click(saveButton());

    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    expect(updateSpy.mock.calls[0][1]).toEqual({
      model_settings: expect.objectContaining({
        "gemini/nano-banana": { resolution: "4K" },
        "openai/gpt-image-2": { resolution: "2K", quality: "low" },
      }),
    });

    first.unmount();
    renderAt("/app/projects/demo/settings?tab=models");
    expect(await screen.findByRole("combobox", { name: "文生图 · 分辨率" })).toHaveTextContent("4K");
    expect(screen.getByRole("combobox", { name: "图生图 · 分辨率" })).toHaveTextContent("2K");
  });

  it.each([
    { options: ["1K", "2K"], showsPicker: true },
    { options: [], showsPicker: false },
  ])("resets a stale i2i resolution independently with catalog options $options", async ({ options, showsPicker }) => {
    const updateSpy = mockProject({
      video_backend: "gemini/veo-3",
      default_image_backend: "gemini/nano-banana",
      image_provider_i2i: "openai/gpt-image-2",
      model_settings: {
        "gemini/nano-banana": { resolution: "4K" },
        "openai/gpt-image-2": { resolution: "512px" },
      },
    });
    vi.spyOn(providerModels, "getProviderModels").mockResolvedValue([
      {
        ...RESOLUTION_PROVIDERS[0],
        models: {
          ...RESOLUTION_PROVIDERS[0].models,
          "nano-banana": { ...RESOLUTION_PROVIDERS[0].models["nano-banana"], resolutions: ["1K", "2K", "4K"] },
        },
      },
      {
        id: "openai",
        display_name: "OpenAI",
        description: "",
        status: "ready",
        media_types: ["image"],
        capabilities: [],
        credential_count: 0,
        models: {
          "gpt-image-2": {
            display_name: "GPT Image 2",
            media_type: "image",
            capabilities: [],
            default: true,
            supported_durations: [],
            resolutions: options,
            qualities: [],
            audio_track: "always_off",
            reference_route_audio_track: "always_off",
            voice_consistency: "none",
          },
        },
      },
    ] as Awaited<ReturnType<typeof providerModels.getProviderModels>>);

    renderAt("/app/projects/demo/settings?tab=models");
    expect(await screen.findByRole("combobox", { name: "文生图 · 分辨率" })).toHaveTextContent("4K");
    const i2iPicker = screen.queryByRole("combobox", { name: "图生图 · 分辨率" });
    expect(i2iPicker !== null).toBe(showsPicker);
    expect(i2iPicker?.textContent?.includes("512px") ?? false).toBe(showsPicker);
    expect(screen.getByText(/已保存的分辨率 512px/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "恢复默认" }));
    fireEvent.click(saveButton());

    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    expect(updateSpy.mock.calls[0][1]).toEqual({
      model_settings: expect.objectContaining({
        "gemini/nano-banana": { resolution: "4K" },
        "openai/gpt-image-2": { resolution: null },
      }),
    });
  });

  it("saves simultaneous video and i2i image resolution edits without overwriting each other and keeps unconfigured i2i clean", async () => {
    const updateSpy = mockProject({
      video_backend: "gemini/veo-3",
      default_image_backend: "gemini/nano-banana",
      image_provider_i2i: "openai/gpt-image-2",
      model_settings: {},
    });
    vi.spyOn(providerModels, "getProviderModels").mockResolvedValue([
      {
        ...RESOLUTION_PROVIDERS[0],
        models: {
          ...RESOLUTION_PROVIDERS[0].models,
          "nano-banana": { ...RESOLUTION_PROVIDERS[0].models["nano-banana"], resolutions: ["1K", "2K", "4K"] },
        },
      },
      {
        id: "openai",
        display_name: "OpenAI",
        description: "",
        status: "ready",
        media_types: ["image"],
        capabilities: [],
        credential_count: 0,
        models: {
          "gpt-image-2": {
            display_name: "GPT Image 2",
            media_type: "image",
            capabilities: [],
            default: true,
            supported_durations: [],
            resolutions: ["1K", "2K"],
            qualities: [],
            audio_track: "always_off",
            reference_route_audio_track: "always_off",
            voice_consistency: "none",
          },
        },
      },
    ] as Awaited<ReturnType<typeof providerModels.getProviderModels>>);

    const user = userEvent.setup();
    renderAt("/app/projects/demo/settings?tab=models");

    const videoPicker = await screen.findByRole("combobox", { name: "分辨率" });
    const t2iPicker = screen.getByRole("combobox", { name: "文生图 · 分辨率" });
    const i2iPicker = screen.getByRole("combobox", { name: "图生图 · 分辨率" });
    expect(t2iPicker).toHaveTextContent("模型默认");
    expect(i2iPicker).toHaveTextContent("模型默认");
    expect(within(sidebar()).getByRole("link", { name: /^模型/ })).not.toHaveAccessibleName(/有未保存的修改/);

    await user.click(videoPicker);
    await user.click(await screen.findByRole("option", { name: "1080p" }));
    await user.click(i2iPicker);
    await user.click(await screen.findByRole("option", { name: "2K" }));
    fireEvent.click(saveButton());

    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    expect(updateSpy.mock.calls[0][1]).toEqual({
      model_settings: {
        "gemini/veo-3": { resolution: "1080p" },
        "gemini/nano-banana": { resolution: null },
        "openai/gpt-image-2": { resolution: "2K" },
      },
    });
  });
});

describe("ProjectSettingsPage – model_settings quality", () => {
  const imageModel = (qualities: string[]) => ({
    display_name: "GPT Image", media_type: "image", capabilities: [], default: false,
    supported_durations: [], resolutions: ["1K", "2K"], qualities,
    audio_track: "always_off", reference_route_audio_track: "always_off", voice_consistency: "none",
  });
  const QUALITY_PROVIDERS = [
    {
      id: "gemini", display_name: "Gemini", description: "", status: "ready", media_types: ["video"],
      capabilities: [], credential_count: 0,
      models: { "veo-3": {
        display_name: "Veo 3", media_type: "video", capabilities: [], default: true,
        supported_durations: [8], resolutions: ["720p", "1080p"], qualities: [],
        audio_track: "controllable", reference_route_audio_track: "controllable", voice_consistency: "soft",
      } },
    },
    {
      id: "openai", display_name: "OpenAI", description: "", status: "ready", media_types: ["image"],
      capabilities: [], credential_count: 0,
      models: { "gpt-image-2": imageModel(["low", "medium", "high"]), "gpt-image-1": imageModel(["low", "high"]) },
    },
  ] as Awaited<ReturnType<typeof providerModels.getProviderModels>>;

  beforeEach(() => {
    mockConfig({
      ...FAKE_CONFIG_WITH_DEFAULTS,
      options: { ...FAKE_CONFIG_WITH_DEFAULTS.options, image_backends: ["openai/gpt-image-2", "openai/gpt-image-1"] },
    });
    vi.spyOn(providerModels, "getProviderModels").mockResolvedValue(QUALITY_PROVIDERS);
  });

  const qualityPicker = () => screen.findByRole("combobox", { name: "画质" });
  const pick = async (user: ReturnType<typeof userEvent.setup>, trigger: HTMLElement, option: string | RegExp) => {
    await user.click(trigger);
    await user.click(await screen.findByRole("option", { name: option }));
  };

  it("shows the stored quality and saves a quality-only change under the executing model", async () => {
    const updateSpy = mockProject({
      default_image_backend: "openai/gpt-image-2",
      model_settings: { "openai/gpt-image-2": { resolution: "1K", quality: "medium" } },
    });
    const user = userEvent.setup();
    renderAt("/app/projects/demo/settings?tab=models");

    const picker = await qualityPicker();
    expect(picker).toHaveTextContent("medium");
    await pick(user, picker, "low");
    expect(within(sidebar()).getByRole("link", { name: /^模型.*有未保存的修改/ })).toBeInTheDocument();
    fireEvent.click(saveButton());

    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    expect(updateSpy.mock.calls[0][1]).toEqual({
      model_settings: {
        "gemini/veo-3": { resolution: null },
        "openai/gpt-image-2": { resolution: "1K", quality: "low" },
      },
    });
  });

  it("drops the quality key when the auto entry is picked again", async () => {
    const updateSpy = mockProject({
      default_image_backend: "openai/gpt-image-2",
      model_settings: { "openai/gpt-image-2": { resolution: "2K", quality: "high" } },
    });
    const user = userEvent.setup();
    renderAt("/app/projects/demo/settings?tab=models");

    await pick(user, await qualityPicker(), "自动（按分辨率档位）");
    fireEvent.click(saveButton());

    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    const saved = updateSpy.mock.calls[0][1].model_settings?.["openai/gpt-image-2"];
    expect(saved).toEqual({ resolution: "2K" });
    expect(saved).not.toHaveProperty("quality");
  });

  it("keeps model A's quality after switching to model B and saving", async () => {
    const updateSpy = mockProject({
      default_image_backend: "openai/gpt-image-2",
      model_settings: { "openai/gpt-image-2": { resolution: "1K", quality: "high" } },
    });
    const user = userEvent.setup();
    renderAt("/app/projects/demo/settings?tab=models");

    expect(await qualityPicker()).toHaveTextContent("high");
    await pick(user, screen.getByRole("combobox", { name: /^默认图片模型$/ }), /gpt-image-1/);
    expect(await qualityPicker()).toHaveTextContent("自动（按分辨率档位）");
    await pick(user, await qualityPicker(), "low");
    fireEvent.click(saveButton());

    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    expect(updateSpy.mock.calls[0][1]).toEqual(
      expect.objectContaining({
        default_image_backend: "openai/gpt-image-1",
        model_settings: {
          "gemini/veo-3": { resolution: null },
          "openai/gpt-image-2": { resolution: "1K", quality: "high" },
          "openai/gpt-image-1": { resolution: null, quality: "low" },
        },
      }),
    );
  });

  it("preserves the target model's saved quality when switching and changing its resolution", async () => {
    const updateSpy = mockProject({
      default_image_backend: "openai/gpt-image-2",
      model_settings: { "openai/gpt-image-1": { resolution: "1K", quality: "high" } },
    });
    const user = userEvent.setup();
    renderAt("/app/projects/demo/settings?tab=models");

    await pick(user, await screen.findByRole("combobox", { name: /^默认图片模型$/ }), /gpt-image-1/);
    const imageCard = (await qualityPicker()).closest("section")!;
    await pick(user, within(imageCard).getByRole("combobox", { name: "分辨率" }), "2K");
    fireEvent.click(saveButton());

    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    expect(updateSpy.mock.calls[0][1].model_settings?.["openai/gpt-image-1"]).toEqual({
      resolution: "2K", quality: "high",
    });
  });

  it("keeps an image model's quality when only a video resolution changes", async () => {
    const updateSpy = mockProject({
      video_backend: "gemini/veo-3",
      default_image_backend: "openai/gpt-image-2",
      model_settings: {
        "gemini/veo-3": { resolution: "720p" },
        "openai/gpt-image-2": { resolution: "2K", quality: "high" },
        "openai/gpt-image-1": { resolution: "1K", quality: "low" },
      },
    });
    const user = userEvent.setup();
    renderAt("/app/projects/demo/settings?tab=models");

    await qualityPicker();
    const [videoResolution] = screen.getAllByRole("combobox", { name: "分辨率" });
    await pick(user, videoResolution, "1080p");
    fireEvent.click(saveButton());

    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    expect(updateSpy.mock.calls[0][1]).toEqual({
      model_settings: {
        "gemini/veo-3": { resolution: "1080p" },
        "openai/gpt-image-2": { resolution: "2K", quality: "high" },
        "openai/gpt-image-1": { resolution: "1K", quality: "low" },
      },
    });
  });

  it("shows a stale stored quality and resolution without rewriting them", async () => {
    const updateSpy = mockProject({
      default_image_backend: "openai/gpt-image-2",
      model_settings: { "openai/gpt-image-2": { resolution: "512px", quality: "LOW" } },
    });
    renderAt("/app/projects/demo/settings?tab=models");

    expect(await qualityPicker()).toHaveTextContent("LOW");
    expect(screen.getByText(/已保存的画质 LOW/)).toBeInTheDocument();
    expect(screen.getByText(/已保存的分辨率 512px/)).toBeInTheDocument();
    expect(within(sidebar()).getByRole("link", { name: /^模型/ })).not.toHaveAccessibleName(/有未保存的修改/);

    fireEvent.click(screen.getByRole("button", { name: "恢复自动" }));
    fireEvent.click(screen.getByRole("button", { name: "恢复默认" }));
    fireEvent.click(saveButton());
    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    expect(updateSpy.mock.calls[0][1]).toEqual({
      model_settings: { "gemini/veo-3": { resolution: null }, "openai/gpt-image-2": { resolution: null } },
    });
  });
});

describe("ProjectSettingsPage – 基础", () => {
  it("falls back to 9:16 aspect ratio highlight when project has no aspect_ratio set", async () => {
    mockProject({});
    renderAt("/app/projects/demo/settings");

    expect(await screen.findByRole("radio", { name: /竖屏 9:16/ })).toBeChecked();
    expect(screen.getByRole("radio", { name: /横屏 16:9/ })).not.toBeChecked();
  });

  it("shows the generation route read-only, with no control to change it", async () => {
    mockProject({ generation_mode: "reference_video" });
    renderAt("/app/projects/demo/settings");

    expect(await screen.findByText(/跳过分镜图，直接用角色、场景、道具图作为参考生成视频/)).toBeInTheDocument();
    expect(screen.getByText(/创建后不能更换生成方式/)).toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: /参考生视频|分镜图生视频/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("switch", { name: /多宫格分镜/ })).not.toBeInTheDocument();
  });

  it("saves the grid assembly toggle on the storyboard route", async () => {
    const updateSpy = mockProject({ generation_mode: "storyboard", grid_storyboard: false });
    renderAt("/app/projects/demo/settings");

    const toggle = await screen.findByRole("switch", { name: /多宫格分镜/ });
    expect(toggle).not.toBeChecked();
    fireEvent.click(toggle);
    expect(toggle).toBeChecked();

    fireEvent.click(saveButton());
    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith("demo", expect.objectContaining({ grid_storyboard: true }));
    });
    expect(updateSpy.mock.calls[0][1]).not.toHaveProperty("generation_mode");
  });

  it("loads, edits and clears the episode target duration", async () => {
    const updateSpy = mockProject({ generation_mode: "storyboard", episode_target_duration: 90 });
    renderAt("/app/projects/demo/settings");

    const input = await screen.findByLabelText(/单集目标时长/);
    expect(input).toHaveValue(90);

    fireEvent.change(input, { target: { value: "120" } });
    fireEvent.click(saveButton());
    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith("demo", expect.objectContaining({ episode_target_duration: 120 }));
    });

    fireEvent.change(screen.getByLabelText(/单集目标时长/), { target: { value: "" } });
    fireEvent.click(saveButton());
    await waitFor(() => {
      expect(updateSpy).toHaveBeenLastCalledWith("demo", expect.objectContaining({ episode_target_duration: null }));
    });
  });

  it("does not save while the episode target duration is out of range", async () => {
    const updateSpy = mockProject({ generation_mode: "storyboard" });
    renderAt("/app/projects/demo/settings");

    fireEvent.change(await screen.findByLabelText(/单集目标时长/), { target: { value: "5" } });
    fireEvent.click(saveButton());
    expect(await screen.findByText(/「基础」中有字段未通过校验/)).toBeInTheDocument();
    expect(updateSpy).not.toHaveBeenCalled();
  });

  it("hides the episode target duration and the grid toggle for ad projects", async () => {
    mockProject({ content_mode: "ad", generation_mode: "storyboard" });
    renderAt("/app/projects/demo/settings");

    expect(await screen.findByText(/先为每个分镜生成分镜图/)).toBeInTheDocument();
    expect(screen.queryByLabelText(/单集目标时长/)).not.toBeInTheDocument();
    expect(screen.queryByRole("switch", { name: /多宫格分镜/ })).not.toBeInTheDocument();
  });

  it("loads and saves the target duration of ad projects", async () => {
    const updateSpy = mockProject({ content_mode: "ad", generation_mode: "storyboard", target_duration: 30 });
    renderAt("/app/projects/demo/settings");

    const group = await screen.findByRole("radiogroup", { name: "目标总时长" });
    await waitFor(() => expect(within(group).getByRole("radio", { name: "30 秒" })).toBeChecked());
    fireEvent.click(within(group).getByRole("radio", { name: "60 秒" }));
    fireEvent.click(saveButton());
    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith("demo", expect.objectContaining({ target_duration: 60 }));
    });
    expect(updateSpy.mock.calls[0][1]).not.toHaveProperty("episode_target_duration");
  });

  it("shows the reading unit of the project source language and saves the speech rate", async () => {
    const updateSpy = mockProject({ source_language: "en", speech_rate_units_per_second: 3 });
    renderAt("/app/projects/demo/settings");

    const input = await screen.findByLabelText(/^语速（可选）$/);
    expect(input).toHaveValue(3);
    expect(screen.getByText("词/秒")).toBeInTheDocument();

    fireEvent.change(input, { target: { value: "4.5" } });
    fireEvent.click(saveButton());
    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith("demo", expect.objectContaining({ speech_rate_units_per_second: 4.5 }));
    });
  });
});

describe("ProjectSettingsPage – 配音", () => {
  it("saves the character voice binding on the reference-video route", async () => {
    const updateSpy = mockProject({ generation_mode: "reference_video" });
    renderAt("/app/projects/demo/settings?tab=voice");

    expect(await screen.findByRole("radio", { name: /^文字描述音色/ })).toBeChecked();
    fireEvent.click(screen.getByRole("radio", { name: /^参考音频/ }));
    fireEvent.click(saveButton());
    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith("demo", expect.objectContaining({ character_voice_binding: "reference_audio" }));
    });
  });

  it("omits the character voice binding on the storyboard route", async () => {
    const updateSpy = mockProject({ generation_mode: "storyboard", character_voice_binding: "reference_audio" });
    renderAt("/app/projects/demo/settings?tab=voice");

    fireEvent.click(await screen.findByRole("radio", { name: "TTS 配音" }));
    expect(screen.queryByRole("radio", { name: /^文字描述音色/ })).not.toBeInTheDocument();
    fireEvent.click(saveButton());
    await waitFor(() => expect(updateSpy).toHaveBeenCalled());
    expect(updateSpy.mock.calls[0][1]).not.toHaveProperty("character_voice_binding");
  });

  it("keeps a saved custom voice when opening and saving the voice settings without candidates", async () => {
    const updateSpy = mockProject({
      narration_delivery: "use_tts",
      audio_backend: "dashscope/qwen3-tts-flash",
      narration_voice: "my-cloned-voice",
    });
    vi.spyOn(API, "getTtsModelCapabilities").mockResolvedValue({ supports_speed: true, voices: [] });
    renderAt("/app/projects/demo/settings?tab=voice");

    expect(await screen.findByLabelText("旁白音色 ID")).toHaveValue("my-cloned-voice");
    fireEvent.change(screen.getByLabelText("配音语速（可选）"), { target: { value: "1.1" } });
    fireEvent.click(saveButton());

    await waitFor(() => expect(updateSpy).toHaveBeenCalled());
    expect(updateSpy.mock.calls[0][1]).toEqual({ narration_speed: 1.1 });
    expect(screen.getByLabelText("旁白音色 ID")).toHaveValue("my-cloned-voice");
  });

  it("clears only the speed, then replaces the group when switching models", async () => {
    const user = userEvent.setup();
    const update = mockProject({
      narration_delivery: "use_tts", audio_backend: "dashscope/qwen3-tts-flash",
      narration_voice: "clone", narration_speed: 1.25,
    });
    mockConfig({ ...FAKE_CONFIG, options: {
      ...FAKE_CONFIG.options, audio_backends: ["dashscope/qwen3-tts-flash", "gemini-aistudio/gemini-3.8-flash-tts"],
    } });
    type Capabilities = Awaited<ReturnType<typeof API.getTtsModelCapabilities>>;
    let resolveCapabilities!: (value: Capabilities) => void;
    const capabilities = new Promise<Capabilities>((resolve) => { resolveCapabilities = resolve; });
    vi.mocked(API.getTtsModelCapabilities).mockImplementation(async (backend) =>
      backend.startsWith("gemini") ? capabilities : { supports_speed: true, voices: [] });
    renderAt("/app/projects/demo/settings?tab=voice");
    fireEvent.change(await screen.findByLabelText("配音语速（可选）"), { target: { value: "" } });
    fireEvent.click(saveButton());
    await waitFor(() => expect(update).toHaveBeenCalledTimes(1));
    expect(update.mock.calls[0][1]).toEqual({ narration_speed: null });
    fireEvent.change(screen.getByLabelText("配音语速（可选）"), { target: { value: "1.1" } });
    await user.click(screen.getByRole("combobox", { name: "TTS 模型" }));
    await user.click(await screen.findByRole("option", { name: /gemini-3.8-flash-tts/ }));
    expect(screen.getByLabelText("旁白音色 ID")).toHaveValue("");
    expect(screen.getByLabelText("配音语速（可选）")).toHaveValue(null);
    expect(screen.getByLabelText("配音语速（可选）")).toBeDisabled();
    resolveCapabilities({ supports_speed: false, voices: [{ id: "Zephyr", label: "Zephyr" }] });
    await waitFor(() => expect(screen.getByLabelText("旁白音色 ID")).toHaveValue("Zephyr"));
    expect(screen.getByLabelText("配音语速（可选）")).toBeDisabled();
    fireEvent.click(saveButton());
    await waitFor(() => expect(update).toHaveBeenCalledTimes(2));
    expect(update.mock.calls[1][1]).toEqual({
      audio_backend: "gemini-aistudio/gemini-3.8-flash-tts", narration_voice: "Zephyr", narration_speed: null,
    });
  });

  it("switching a TTS project to post-production writes only the delivery and keeps the snapshot", async () => {
    const updateSpy = mockProject({
      content_mode: "drama",
      narration_delivery: "use_tts",
      audio_backend: "dashscope/qwen3-tts-flash",
      narration_voice: "Cherry",
      narration_speed: 0.9,
    });
    renderAt("/app/projects/demo/settings?tab=voice");

    expect(await screen.findByLabelText("旁白音色 ID")).toHaveValue("Cherry");
    fireEvent.click(screen.getByRole("radio", { name: "后期配音" }));
    fireEvent.click(saveButton());

    await waitFor(() => expect(updateSpy).toHaveBeenCalled());
    const patch = updateSpy.mock.calls[0][1];
    expect(patch).toHaveProperty("narration_delivery", "post_production");
    for (const key of ["audio_backend", "narration_voice", "narration_speed"]) {
      expect(patch).not.toHaveProperty(key);
    }
  });

  it("can follow global settings, save a project override and return to inheritance", async () => {
    const updateSpy = mockProject({ content_mode: "narration", narration_delivery: "post_production" });
    renderAt("/app/projects/demo/settings?tab=voice");
    fireEvent.click(await screen.findByRole("radio", { name: "TTS 配音" }));
    expect(screen.getByText("Ethan")).toBeVisible();
    fireEvent.click(screen.getByRole("radio", { name: "项目覆盖" }));
    expect(screen.getByLabelText("旁白音色 ID")).toHaveValue("Ethan");
    fireEvent.click(saveButton());
    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    expect(updateSpy.mock.calls[0][1]).toEqual({
      narration_delivery: "use_tts", audio_backend: "dashscope/qwen3-tts-flash",
      narration_voice: "Ethan", narration_speed: 1.2,
    });
    fireEvent.click(screen.getByRole("radio", { name: "跟随全局" }));
    fireEvent.click(saveButton());
    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(2));
    expect(updateSpy.mock.calls[1][1]).toEqual({ audio_backend: null });
  });

  it("leaves a legacy post-production audio backend untouched when saving other settings", async () => {
    const updateSpy = mockProject({
      content_mode: "narration",
      narration_delivery: "post_production",
      audio_backend: "dashscope",
    });
    renderAt("/app/projects/demo/settings");

    fireEvent.click(await screen.findByRole("switch", { name: /多宫格分镜/ }));
    fireEvent.click(saveButton());

    await waitFor(() => expect(updateSpy).toHaveBeenCalled());
    expect(updateSpy.mock.calls[0][1]).not.toHaveProperty("audio_backend");
  });
});

describe("ProjectSettingsPage – 项目文件", () => {
  const fileEntry = {
    name: "episode_2.json",
    path: "episode_2.json",
    type: "file" as const,
    size: 12,
    modified_at: "2026-12-01T08:00:00+00:00",
    role: "referenced" as const,
    owner: { kind: "episode" as const, episode: 2 },
  };

  beforeEach(() => {
    sessionStorage.clear();
    vi.spyOn(API, "getFileView").mockResolvedValue({ path: "", entries: [fileEntry] });
  });

  it("独立加载，不读取设置表单数据，也不显示保存栏；设置读取失败时同样能浏览", async () => {
    const config = vi.spyOn(API, "getSystemConfig").mockRejectedValue(new Error("配置服务不可用"));
    mockProject({});
    renderAt("/app/projects/demo/settings?tab=files");

    const tree = await screen.findByRole("navigation", { name: "项目文件" });
    expect(await within(tree).findByRole("button", { name: /episode_2\.json/ })).toBeInTheDocument();
    expect(within(sidebar()).getByRole("link", { name: "项目文件" })).toHaveAttribute("aria-current", "page");
    expect(screen.queryByRole("button", { name: "保存" })).not.toBeInTheDocument();
    expect(config).not.toHaveBeenCalled();
  });

  it("表单有未保存修改时切到项目文件会拦截，放弃修改后进入", async () => {
    const updateSpy = mockProject({});
    const { location } = renderAt("/app/projects/demo/settings");

    fireEvent.click(await screen.findByRole("radio", { name: /横屏 16:9/ }));
    fireEvent.click(within(sidebar()).getByRole("link", { name: "项目文件" }));

    const dialog = await screen.findByRole("alertdialog", { name: "有未保存的修改" });
    expect(location.history.at(-1)).toBe("/app/projects/demo/settings");
    fireEvent.click(within(dialog).getByRole("button", { name: "放弃修改" }));

    await waitFor(() => expect(location.history.at(-1)).toBe("/app/projects/demo/settings?tab=files"));
    expect(await screen.findByRole("navigation", { name: "项目文件" })).toBeInTheDocument();
    expect(updateSpy).not.toHaveBeenCalled();
  });

  it("保存画幅并从项目文件返回后，等待读取完成再显示保存后的表单", async () => {
    const update = mockProject({ aspect_ratio: "9:16" });
    renderAt("/app/projects/demo/settings");

    fireEvent.click(await screen.findByRole("radio", { name: /横屏 16:9/ }));
    fireEvent.click(saveButton());
    await waitFor(() => expect(within(sidebar()).getByRole("link", { name: "基础" })).toBeInTheDocument());
    expect(update).toHaveBeenCalledWith("demo", { aspect_ratio: "16:9" });
    fireEvent.click(within(sidebar()).getByRole("link", { name: "项目文件" }));
    await screen.findByRole("navigation", { name: "项目文件" });

    const reload = createDeferred<WorkspaceResult>();
    vi.mocked(API.getWorkspace).mockReturnValueOnce(reload.promise);
    fireEvent.click(within(sidebar()).getByRole("link", { name: "基础" }));
    expect(screen.getByText("加载中…")).toBeVisible();
    expect(screen.queryByRole("radio", { name: /横屏 16:9/ })).not.toBeInTheDocument();

    const saved = await update.mock.results[0].value;
    reload.resolve(makeWorkspaceResponse(saved.project));
    expect(await screen.findByRole("radio", { name: /横屏 16:9/ })).toBeChecked();
  });

  it("文件对象链接带项目前缀跳回工作台；返回按钮回到进入设置前的单集视图", async () => {
    mockProject({});
    sessionStorage.setItem("arcreel:workspaceReturnTo", "/app/projects/demo/episodes/3?view=edit");
    const { location } = renderAt("/app/projects/demo/settings?tab=files");

    fireEvent.click(await screen.findByRole("button", { name: /episode_2\.json/ }));
    expect(await screen.findByRole("link", { name: "打开这一集" })).toHaveAttribute("href", "/app/projects/demo/episodes/2");

    fireEvent.click(screen.getByRole("button", { name: "返回" }));
    await waitFor(() => expect(location.history.at(-1)).toBe("/app/projects/demo/episodes/3?view=edit"));
  });

  it("返回目标属于其他项目时回到本项目概览", async () => {
    mockProject({});
    sessionStorage.setItem("arcreel:workspaceReturnTo", "/app/projects/other/episodes/3");
    const { location } = renderAt("/app/projects/demo/settings?tab=files");

    fireEvent.click(await screen.findByRole("button", { name: "返回" }));
    await waitFor(() => expect(location.history.at(-1)).toBe("/app/projects/demo"));
  });
});

describe("ProjectSettingsPage – Agent 配置状态行", () => {
  const statusRow = () => screen.getByRole("region", { name: "Agent 配置" });

  it("uses a compact built-in row on the memory page, also reached from the old agent tab link", async () => {
    mockProject({});
    renderAt("/app/projects/demo/settings?tab=agent");

    expect(await within(await screen.findByRole("region", { name: "Agent 配置" })).findByText("使用内置配置")).toBeInTheDocument();
    expect(within(sidebar()).getByRole("link", { name: "项目记忆" })).toHaveAttribute("aria-current", "page");
    expect(within(statusRow()).queryByRole("button")).not.toBeInTheDocument();
    expect(within(sidebar()).queryByRole("link", { name: "Agent 配置" })).not.toBeInTheDocument();
  });

  it("shows the load error in the row and retries", async () => {
    mockProject({});
    const status = vi
      .spyOn(API, "getAgentProfileStatus")
      .mockRejectedValueOnce(new Error("磁盘不可读"))
      .mockResolvedValue({ customized: false, customized_files: [] });
    renderAt("/app/projects/demo/settings?tab=memory");

    expect(await screen.findByText(/无法读取 Agent 配置状态：磁盘不可读/)).toBeInTheDocument();
    fireEvent.click(within(statusRow()).getByRole("button", { name: "重试" }));

    expect(await within(statusRow()).findByText("使用内置配置")).toBeInTheDocument();
    expect(status).toHaveBeenCalledTimes(2);
  });

  it("expands customized files and restores the built-in profile only after confirmation", async () => {
    mockProject({});
    vi.spyOn(API, "getAgentProfileStatus").mockResolvedValue({
      customized: true,
      customized_files: ["CLAUDE.md", ".claude/agents/legacy.md"],
    });
    const resetSpy = vi.spyOn(API, "resetAgentProfile").mockResolvedValue({ customized: false, customized_files: [] });
    renderAt("/app/projects/demo/settings?tab=memory");

    expect(await within(await screen.findByRole("region", { name: "Agent 配置" })).findByText("已定制 2 个文件")).toBeInTheDocument();
    expect(within(statusRow()).getByText(".claude/agents/legacy.md")).toBeInTheDocument();
    fireEvent.click(within(statusRow()).getByRole("button", { name: "恢复内置配置" }));
    const dialog = await screen.findByRole("alertdialog", { name: "恢复内置 Agent 配置？" });
    expect(resetSpy).not.toHaveBeenCalled();
    expect(within(dialog).getByText(/重新连接/)).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole("button", { name: "恢复内置配置" }));
    await waitFor(() => expect(resetSpy).toHaveBeenCalledWith("demo"));
    expect(await within(statusRow()).findByText("使用内置配置")).toBeInTheDocument();
    expect(within(statusRow()).queryByText("CLAUDE.md")).not.toBeInTheDocument();
  });

  it("keeps the dialog open with the new list when customized files change during confirmation", async () => {
    mockProject({});
    const initialStatus = { customized: true, customized_files: ["CLAUDE.md"] };
    const changedStatus = { customized: true, customized_files: [".claude/agents/new.md", "CLAUDE.md"] };
    vi.spyOn(API, "getAgentProfileStatus")
      .mockResolvedValueOnce(initialStatus)
      .mockResolvedValueOnce(initialStatus)
      .mockResolvedValue(changedStatus);
    const resetSpy = vi.spyOn(API, "resetAgentProfile");
    renderAt("/app/projects/demo/settings?tab=memory");

    fireEvent.click(await screen.findByRole("button", { name: "恢复内置配置" }));
    const dialog = await screen.findByRole("alertdialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "恢复内置配置" }));

    expect(await within(dialog).findByText(/确认期间定制文件有变化/)).toBeInTheDocument();
    expect(within(dialog).getByText(".claude/agents/new.md")).toBeInTheDocument();
    expect(screen.getByRole("alertdialog")).toBeInTheDocument();
    expect(resetSpy).not.toHaveBeenCalled();
  });
});
