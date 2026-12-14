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

describe("ProjectSettingsPage – 基础", () => {

  it("梗概已保存但画幅失败，重试只补交画幅，保留另窗的题材", async () => {
    const overview = { synopsis: "本地梗概", genre: "悬疑" };
    const update = mockProject({ overview: { genre: "冒险" } })
      .mockRejectedValueOnce(new Error("画幅保存失败"))
      .mockResolvedValueOnce({
        success: true,
        project: { title: "Demo", content_mode: "narration", style: "", episodes: [], characters: {}, aspect_ratio: "16:9", overview },
      });
    const story = vi.spyOn(API, "updateOverview").mockResolvedValue({ success: true, overview });
    renderAt("/app/projects/demo/settings");
    fireEvent.change(await screen.findByLabelText("梗概"), { target: { value: "本地梗概" } });
    const landscape = screen.getByRole("radio", { name: /横屏 16:9/ });
    fireEvent.click(landscape);
    fireEvent.click(saveButton());
    expect(await screen.findByText(/画幅保存失败/)).toBeInTheDocument();
    expect(landscape).toBeChecked();
    expect(screen.getByLabelText("题材")).toHaveValue("悬疑");
    fireEvent.click(saveButton());

    expect(await screen.findByText("已保存")).toBeInTheDocument();
    expect(story.mock.calls).toEqual([["demo", { synopsis: "本地梗概" }, { synopsis: "" }]]);
    expect(update).toHaveBeenNthCalledWith(2, "demo", { aspect_ratio: "16:9" });
  });

  it.each(["仅保存梗概", "梗概保存后画幅失败"])("%s，保存中续写按原值校验，冲突保留输入且不回写另窗的世界观", async (scenario) => {
    const update = mockProject({ overview: { genre: "冒险" } }).mockRejectedValue(new Error("画幅保存失败"));
    const pending = createDeferred<Awaited<ReturnType<typeof API.updateOverview>>>();
    const story = vi.spyOn(API, "updateOverview")
      .mockReturnValueOnce(pending.promise)
      .mockRejectedValueOnce(new ApiRequestError("故事设定冲突", undefined, 409));
    renderAt("/app/projects/demo/settings");
    const synopsis = await screen.findByLabelText("梗概");
    const genre = screen.getByLabelText("题材");
    if (scenario === "梗概保存后画幅失败") fireEvent.click(screen.getByRole("radio", { name: /横屏 16:9/ }));
    fireEvent.change(synopsis, { target: { value: "初稿" } });
    fireEvent.click(saveButton());
    fireEvent.change(synopsis, { target: { value: "续稿" } });
    fireEvent.change(genre, { target: { value: "科幻" } });
    pending.resolve({ success: true, overview: { synopsis: "初稿", genre: "悬疑", world_setting: "另窗世界观" } });

    await waitFor(() => expect(saveButton()).toBeEnabled());
    fireEvent.click(saveButton());
    expect(await screen.findByText(/故事设定冲突/)).toBeInTheDocument();
    expect(update).toHaveBeenCalledTimes(scenario === "梗概保存后画幅失败" ? 1 : 0);
    expect(story).toHaveBeenLastCalledWith("demo", { synopsis: "续稿", genre: "科幻" }, { synopsis: "初稿", genre: "冒险" });
    expect(synopsis).toHaveValue("续稿");
    expect(genre).toHaveValue("科幻");
    expect(screen.getByLabelText("世界观")).toHaveValue("另窗世界观");

    fireEvent.click(screen.getByRole("button", { name: "放弃修改" }));
    expect(synopsis).toHaveValue("初稿");
    expect(genre).toHaveValue("悬疑");
  });

  it("does not save while the episode target duration is out of range", async () => {
    const updateSpy = mockProject({ generation_mode: "storyboard" });
    renderAt("/app/projects/demo/settings");

    fireEvent.change(await screen.findByLabelText(/单集目标时长/), { target: { value: "5" } });
    fireEvent.click(saveButton());
    expect(await screen.findByText(/「基础」中有字段未通过校验/)).toBeInTheDocument();
    expect(updateSpy).not.toHaveBeenCalled();
  });
});

describe("ProjectSettingsPage – 配音", () => {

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
});

describe("ProjectSettingsPage – Agent 配置状态行", () => {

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
