import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import userEvent from "@testing-library/user-event";

globalThis.URL.createObjectURL ??= vi.fn(() => "blob:mock");
globalThis.URL.revokeObjectURL ??= vi.fn();
import { CreateProjectModal } from "./CreateProjectModal";
import { API } from "@/api";
import { useProjectsStore } from "@/stores/projects-store";
import { useAppStore } from "@/stores/app-store";

const navigateMock = vi.fn();
vi.mock("wouter", () => ({
  useLocation: () => ["/app/projects", navigateMock],
}));

const mockSysConfig = {
  settings: {
    default_video_backend: "",
    default_image_backend: "",
    default_text_backend: "",
    text_backend_simple: "",
    text_backend_complex: "",
    video_generate_audio: false,
    agent_configured: false,
    agent_session_cleanup_delay_seconds: 0,
    agent_max_concurrent_sessions: 0,
  },
  options: {
    video_backends: ["gemini-aistudio/veo-3"],
    image_backends: ["gemini-aistudio/nano-banana"],
    text_backends: ["gemini-aistudio/g25"],
    audio_backends: ["dashscope/qwen3-tts-flash"],
    provider_names: { "gemini-aistudio": "Gemini AI Studio", dashscope: "DashScope" },
  },
};

const narrationDefaults = {
  audio_backend: "dashscope/qwen3-tts-flash",
  narration_voice: "Cherry",
  narration_speed: 1.1,
};

const mockProviders = {
  providers: [
    {
      id: "gemini-aistudio",
      display_name: "Gemini AI Studio",
      description: "",
      status: "ready" as const,
      media_types: ["video", "image", "text"],
      capabilities: [],
      credential_count: 0,
      models: {
        "veo-3": {
          display_name: "veo-3",
          media_type: "video",
          capabilities: [],
          default: false,
          supported_durations: [4, 6, 8],
        },
      },
    },
  ],
};

function stubModelVideoCapabilities() {
  vi.spyOn(API, "getModelVideoCapabilities").mockImplementation((backend) => {
    const durations = backend === "ark/seedance" ? [5, 10] : [4, 6, 8];
    const [provider_id, model] = backend.split("/");
    return Promise.resolve({
      provider_id,
      model,
      supported_durations: durations,
      max_duration: Math.max(...durations),
      max_reference_images: 3,
      first_frame: true,
      last_frame: true,
      source: "registry",
      voice_consistency: "soft",
      duration_constraints: {
        resolution: null,
        uses_reference_images: false,
        allowed: durations,
        excluded: {},
      },
    });
  });
}

function installStubs(name = "demo-proj") {
  navigateMock.mockClear();
  useProjectsStore.setState(useProjectsStore.getInitialState(), true);
  useProjectsStore.setState({ showCreateModal: true });
  useAppStore.setState(useAppStore.getInitialState(), true);
  vi.spyOn(API, "getSystemConfig").mockResolvedValue(mockSysConfig as never);
  vi.spyOn(API, "getProviders").mockResolvedValue(mockProviders as never);
  vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
  vi.spyOn(API, "getNarrationDefaults").mockResolvedValue(narrationDefaults);
  vi.spyOn(API, "getAutoBackends").mockResolvedValue({ t2i: null, i2i: null, i2v: null, r2v: null, text: null });
  vi.spyOn(API, "getTtsModelCapabilities").mockResolvedValue({ supports_speed: true, voices: [] });
  stubModelVideoCapabilities();
  vi.spyOn(API, "createProject").mockResolvedValue({ success: true, name, project: {} as never });
  vi.spyOn(API, "uploadStyleImage").mockResolvedValue({
    success: true,
    style_image: "",
    style_description: "",
    url: "",
  });
}

const nextButton = () => screen.getByRole("button", { name: /^(下一步|Next)$/ });
const clickNext = () => fireEvent.click(nextButton());
const createButton = () => screen.findByRole("button", { name: /^(创建项目|Create Project)$/ });

async function openAdvanced() {
  fireEvent.click(await screen.findByRole("button", { name: "调整" }));
}

function fillBasics({ mode = "旁白/解说", route = "分镜图生视频" }: { mode?: string; route?: string } = {}) {
  fireEvent.change(screen.getByRole("textbox", { name: "项目标题" }), { target: { value: "demo" } });
  fireEvent.click(screen.getByRole("radio", { name: new RegExp(mode) }));
  fireEvent.click(screen.getByRole("radio", { name: new RegExp(route) }));
}

async function walkToStyle() {
  clickNext();
  const create = await createButton();
  await waitFor(() => expect(create).toBeEnabled());
  return create;
}

function pickCustomStyleFile() {
  fireEvent.click(screen.getByRole("tab", { name: "自定义" }));
  const file = new File(["content"], "style.png", { type: "image/png" });
  const fileInput = document.querySelector("input[type='file']") as HTMLInputElement;
  Object.defineProperty(fileInput, "files", { value: [file], configurable: true });
  fireEvent.change(fileInput);
  return file;
}

describe("CreateProjectModal", () => {
  beforeEach(() => installStubs());

  it("creates the project once, only from the last step, and opens it", async () => {
    render(<CreateProjectModal />);
    fillBasics();
    clickNext();
    const create = await createButton();
    expect(API.createProject).not.toHaveBeenCalled();
    await waitFor(() => expect(create).toBeEnabled());
    fireEvent.click(create);
    fireEvent.click(create);
    await waitFor(() => expect(API.createProject).toHaveBeenCalledTimes(1));
    const payload = vi.mocked(API.createProject).mock.calls[0][0];
    expect(payload).toEqual(
      expect.objectContaining({
        title: "demo",
        content_mode: "narration",
        aspect_ratio: "9:16",
        generation_mode: "storyboard",
        grid_storyboard: false,
        style_template_id: "live_premium_drama",
        video_backend: null,
        default_image_backend: null,
        default_duration: null,
        narration_delivery: "post_production",
      }),
    );
    for (const key of ["audio_backend", "target_duration", "episode_target_duration", "speech_rate_units_per_second"]) {
      expect(payload).not.toHaveProperty(key);
    }
    expect(navigateMock).toHaveBeenCalledWith("/app/projects/demo-proj");
    expect(useProjectsStore.getState().showCreateModal).toBe(false);
  });

  it("names the fields to fix and focuses the first one instead of creating while durations are out of range", async () => {
    render(<CreateProjectModal />);
    fillBasics();
    clickNext();
    fireEvent.change(await screen.findByLabelText(/^语速（可选）$/), { target: { value: "99" } });
    fireEvent.change(screen.getByLabelText(/单集目标时长/), { target: { value: "5" } });
    const create = await createButton();
    expect(create).toHaveAccessibleDescription("请修正：单集目标时长、语速");
    fireEvent.click(create);
    expect(screen.getByLabelText(/单集目标时长/)).toHaveFocus();
    expect(API.createProject).not.toHaveBeenCalled();
  });

  it("revalidates duration and resolution when step 1 switches the executing video model", async () => {
    vi.spyOn(API, "getSystemConfig").mockResolvedValue({
      ...mockSysConfig,
      settings: {
        ...mockSysConfig.settings,
        default_video_backend_i2v: "gemini-aistudio/veo-3",
        default_video_backend_r2v: "ark/seedance",
      },
    } as never);
    vi.spyOn(API, "getProviders").mockResolvedValue({
      providers: [
        {
          id: "gemini-aistudio", display_name: "Gemini AI Studio", description: "", status: "ready" as const,
          media_types: ["video", "image", "text"], capabilities: [], credential_count: 0,
          models: {
            "veo-3": {
              display_name: "veo-3", media_type: "video", capabilities: [], default: false,
              supported_durations: [4, 6, 8],
              resolutions: ["720p", "1080p"],
            },
          },
        },
        {
          id: "ark", display_name: "Ark", description: "", status: "ready" as const,
          media_types: ["video"], capabilities: [], credential_count: 0,
          models: {
            seedance: {
              display_name: "seedance", media_type: "video", capabilities: [], default: false,
              supported_durations: [5, 10],
              resolutions: ["720p"],
            },
          },
        },
      ],
    } as never);

    render(<CreateProjectModal />);
    fillBasics();
    clickNext();
    await openAdvanced();
    fireEvent.click(await screen.findByRole("radio", { name: "4 秒" }));
    fireEvent.change(screen.getByRole("combobox", { name: /分辨率/ }), { target: { value: "1080p" } });
    fireEvent.click(screen.getByRole("button", { name: "上一步" }));
    fireEvent.click(screen.getByRole("radio", { name: /参考生视频/ }));
    fireEvent.click(await walkToStyle());
    await waitFor(() =>
      expect(API.createProject).toHaveBeenCalledWith(
        expect.objectContaining({ generation_mode: "reference_video", default_duration: null }),
      ),
    );
    const payload = vi.mocked(API.createProject).mock.calls[0][0] as { model_settings?: Record<string, unknown> };
    expect(payload.model_settings).toBeUndefined();
  });

  it("lets step 2 pick independent t2i and i2i image resolutions when global defaults use different models", async () => {
    vi.spyOn(API, "getSystemConfig").mockResolvedValue({
      ...mockSysConfig,
      settings: {
        ...mockSysConfig.settings,
        default_image_backend_t2i: "gemini-aistudio/nano-banana",
        default_image_backend_i2i: "openai/gpt-image-2",
      },
      options: {
        ...mockSysConfig.options,
        image_backends: ["gemini-aistudio/nano-banana", "openai/gpt-image-2"],
        provider_names: { "gemini-aistudio": "Gemini AI Studio", openai: "OpenAI" },
      },
    } as never);
    vi.spyOn(API, "getProviders").mockResolvedValue({
      providers: [
        {
          ...mockProviders.providers[0],
          models: {
            ...mockProviders.providers[0].models,
            "nano-banana": {
              display_name: "Nano Banana",
              media_type: "image",
              capabilities: [],
              default: true,
              supported_durations: [],
              resolutions: ["1K", "2K", "4K"],
              qualities: [],
            },
          },
        },
        {
          id: "openai",
          display_name: "OpenAI",
          description: "",
          status: "ready" as const,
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
            },
          },
        },
      ],
    } as never);

    const user = userEvent.setup();
    render(<CreateProjectModal />);
    fillBasics();
    clickNext();
    await openAdvanced();

    const t2iPicker = await screen.findByRole("combobox", { name: "文生图 · 分辨率" });
    const i2iPicker = screen.getByRole("combobox", { name: "图生图 · 分辨率" });
    await user.click(t2iPicker);
    await user.click(await screen.findByRole("option", { name: "4K" }));
    await user.click(i2iPicker);
    expect(screen.queryByRole("option", { name: "4K" })).not.toBeInTheDocument();
    await user.click(await screen.findByRole("option", { name: "2K" }));

    fireEvent.click(await createButton());

    await waitFor(() => expect(API.createProject).toHaveBeenCalled());
    const payload = vi.mocked(API.createProject).mock.calls[0][0] as { model_settings?: Record<string, unknown> };
    expect(payload.model_settings).toEqual({
      "gemini-aistudio/nano-banana": { resolution: "4K" },
      "openai/gpt-image-2": { resolution: "2K" },
    });
  });

  it("uploads the custom style image after creating the project", async () => {
    render(<CreateProjectModal />);
    fillBasics();
    const create = await walkToStyle();
    const file = pickCustomStyleFile();
    fireEvent.click(create);

    await waitFor(() =>
      expect(API.createProject).toHaveBeenCalledWith(expect.objectContaining({ style_template_id: null })),
    );
    await waitFor(() => expect(API.uploadStyleImage).toHaveBeenCalledWith("demo-proj", file));
  });
});

describe("CreateProjectModal ad mode", () => {
  beforeEach(() => installStubs("ad-proj"));

  it("holds creation until a custom total length is a positive whole number", async () => {
    render(<CreateProjectModal />);
    fillBasics({ mode: "广告" });
    fireEvent.change(screen.getByRole("textbox", { name: /广告简报/ }), { target: { value: "卖点" } });
    clickNext();
    fireEvent.click(await screen.findByRole("radio", { name: "自定义" }));
    const create = await createButton();
    expect(create).toHaveAccessibleDescription("请修正：作品总时长");
    fireEvent.click(create);
    expect(API.createProject).not.toHaveBeenCalled();
    const custom = screen.getByRole("spinbutton", { name: "自定义作品总时长（秒）" });
    expect(custom).toHaveFocus();
    fireEvent.change(custom, { target: { value: "45" } });
    await waitFor(() => expect(create).not.toHaveAccessibleDescription());
    fireEvent.click(create);
    await waitFor(() =>
      expect(API.createProject).toHaveBeenCalledWith(expect.objectContaining({ target_duration: 45, brief: "卖点" })),
    );
  });
});
