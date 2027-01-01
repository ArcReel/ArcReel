import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import "@/i18n";
import { projectModelCapabilities } from "@/hooks/useModelCapabilities";
import type { ModelCandidatesResponse, ProviderInfo } from "@/types";
import { ProjectModelsCard } from "./ProjectModelsCard";

function videoProvider(id: string, displayName: string, modelId: string, durations: number[], resolutions: string[]): ProviderInfo {
  return {
    id,
    display_name: displayName,
    description: "",
    status: "ready",
    media_types: ["video"],
    capabilities: [],
    credential_count: 0,
    models: {
      [modelId]: {
        display_name: modelId,
        media_type: "video",
        capabilities: [],
        default: false,
        supported_durations: durations,
        resolutions,
        qualities: [],
        audio_track: "controllable",
        reference_route_audio_track: "controllable",
        voice_consistency: "soft",
      },
    },
  };
}

const PROVIDERS: ProviderInfo[] = [
  videoProvider("gemini", "Gemini", "veo-3", [4, 6, 8], ["720p", "1080p"]),
  videoProvider("ark", "Ark", "seedance", [5, 8, 10], ["720p"]),
];

const CANDIDATES: ModelCandidatesResponse = {
  image: { default: [], buckets: { t2i: [], i2i: [] }, filtered: {} },
  video: {
    default: ["gemini/veo-3", "ark/seedance"],
    buckets: { i2v: ["gemini/veo-3", "ark/seedance"], r2v: ["ark/seedance"] },
    filtered: {},
  },
  provider_names: { gemini: "Gemini", ark: "Ark" },
  model_names: {},
  lifecycle: {},
};

const EMPTY_VALUE = {
  videoBackend: "", videoProviderI2V: "", videoProviderR2V: "",
  imageBackendDefault: "", imageBackendT2I: "", imageBackendI2I: "",
  defaultDuration: null, videoResolution: null, imageResolution: null, imageQuality: null,
};

const EMPTY_GLOBALS = {
  video: "", videoI2V: "", videoR2V: "",
  image: "", imageT2I: "", imageI2I: "",
};

describe("ProjectModelsCard", () => {
  it("shares the resolution field when both reference video routes use one model", () => {
    const props = {
      providers: PROVIDERS, candidates: CANDIDATES, usesReferenceImages: true,
      capabilities: projectModelCapabilities(null, null, "", true),
      i2vError: null, options: { videoBackends: CANDIDATES.video.default, imageBackends: [], providerNames: {} },
      globalDefaults: EMPTY_GLOBALS, onChange: vi.fn(),
    };
    const value = { ...EMPTY_VALUE, videoBackend: "ark/seedance", videoResolutions: {} };
    const { rerender } = render(<ProjectModelsCard {...props} value={value} />);
    expect(screen.getAllByRole("combobox", { name: /分辨率/ })).toHaveLength(1);
    rerender(<ProjectModelsCard {...props} value={{ ...value, videoProviderI2V: "gemini/veo-3" }} />);
    expect(screen.getAllByRole("combobox", { name: /分辨率/ })).toHaveLength(2);
  });

  it("offers only supported custom durations and respects model-controlled audio", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    const audio = vi.fn();
    const durations = [3, 4, 5, 6, 7];
    const provider = videoProvider("ark", "Ark", "seedance", durations, []);
    const props = {
      providers: [provider],
      capabilities: { ...projectModelCapabilities(null, null, "", false), supportedDurations: durations },
      i2vError: null,
      options: { videoBackends: ["ark/seedance"], imageBackends: [], providerNames: {} },
      globalDefaults: { ...EMPTY_GLOBALS, video: "ark/seedance" },
      onChange,
      onVideoGenerateAudioChange: audio,
    };
    const { rerender } = render(<ProjectModelsCard {...props} value={EMPTY_VALUE} />);
    expect(screen.queryByRole("slider")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "关闭" }));
    expect(audio).toHaveBeenCalledWith(false);
    await user.click(screen.getByRole("button", { name: "自定义" }));
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ defaultDuration: 5 }));
    provider.models!.seedance.audio_track = "always_on";
    rerender(<ProjectModelsCard {...props} value={{ ...EMPTY_VALUE, defaultDuration: 5 }} videoGenerateAudio={false} />);
    expect(screen.getByText("有声 · 由模型决定")).toBeVisible();
    expect(screen.queryByRole("button", { name: "关闭" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "改为开启" }));
    expect(audio).toHaveBeenLastCalledWith(true);
    fireEvent.change(screen.getByRole("slider", { name: "默认时长" }), { target: { value: "7" } });
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ defaultDuration: 7 }));
    await user.click(screen.getByRole("button", { name: "自动" }));
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ defaultDuration: null }));
  });

  it("clears unsupported defaultDuration and keeps supported duration when switching executing video model", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    const props = {
      providers: PROVIDERS,
      capabilities: projectModelCapabilities(null, null, "", false),
      i2vError: null,
      options: {
        videoBackends: ["gemini/veo-3", "ark/seedance"],
        imageBackends: [],
        providerNames: { gemini: "Gemini", ark: "Ark" },
      },
      candidates: CANDIDATES,
      globalDefaults: EMPTY_GLOBALS,
      onChange,
    };

    const { rerender } = render(
      <ProjectModelsCard
        {...props}
        value={{ ...EMPTY_VALUE, videoBackend: "gemini/veo-3", defaultDuration: 4, videoResolution: "1080p" }}
      />,
    );

    expect(screen.queryByText("文本模型")).not.toBeInTheDocument();
    await user.click(screen.getAllByText("按用途指定模型")[0]);
    await user.click(screen.getByRole("combobox", { name: "图生视频" }));
    await user.click(await screen.findByRole("option", { name: /seedance/ }));
    expect(onChange).toHaveBeenCalledWith(
      expect.objectContaining({ videoProviderI2V: "ark/seedance", defaultDuration: null, videoResolution: null }),
    );

    onChange.mockClear();
    rerender(
      <ProjectModelsCard
        {...props}
        value={{ ...EMPTY_VALUE, videoBackend: "gemini/veo-3", defaultDuration: 8 }}
      />,
    );
    await user.click(screen.getByRole("combobox", { name: "图生视频" }));
    await user.click(await screen.findByRole("option", { name: /seedance/ }));
    expect(onChange).toHaveBeenCalledWith(
      expect.objectContaining({ videoProviderI2V: "ark/seedance", defaultDuration: 8 }),
    );
  });
});
