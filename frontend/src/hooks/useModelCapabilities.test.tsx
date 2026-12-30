import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { API, ApiRequestError } from "@/api";
import {
  durationOutOfRangeReason,
  projectModelCapabilities,
  useModelCapabilities,
} from "@/hooks/useModelCapabilities";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { DurationConstraints, VideoCapabilities } from "@/types";

const PROJECT = "demo-project";
const BACKEND = "gemini/veo-3";

function constraints(overrides: Partial<DurationConstraints> = {}): DurationConstraints {
  return {
    resolution: null,
    uses_reference_images: false,
    allowed: [4, 6, 8],
    excluded: {},
    ...overrides,
  };
}

function caps(overrides: Partial<VideoCapabilities> = {}): VideoCapabilities {
  return {
    provider_id: "gemini",
    model: "veo-3",
    supported_durations: [8, 4, 6],
    max_duration: 8,
    max_reference_images: 3,
    first_frame: true,
    last_frame: true,
    source: "registry",
    voice_consistency: "soft",
    supports_reference_audio: true,
    supports_reference_audio_with_end_frame: false,
    duration_constraints: constraints(),
    ...overrides,
  };
}

describe("projectModelCapabilities & durationOutOfRangeReason (zero-mock pure projections)", () => {
  it("projects sorted raw durations, narrowed constraints, planning fallback, and frame/voice flags", () => {
    const projected = projectModelCapabilities(
      {
        key: "k1",
        contextKey: "c1",
        caps: caps({
          duration_endpoint_fixed: true,
          first_frame: true,
          last_frame: false,
          voice_consistency: "native",
          duration_constraints: constraints({
            resolution: "1080p",
            allowed: [8],
            planning: [4, 8],
            excluded: { "4": "resolution", "6": "resolution" },
          }),
        }),
        unresolved: false,
        error: null,
      },
      "k1",
      "c1",
      false,
    );

    expect(projected).toEqual({
      rawDurations: [4, 6, 8],
      supportedDurations: [8],
      planningDurations: [4, 8],
      excludedDurations: { "4": "resolution", "6": "resolution" },
      durationEndpointFixed: true,
      resolvedVideoBackend: "gemini/veo-3",
      resolvedResolution: "1080p",
      firstFrame: true,
      lastFrame: false,
      voiceConsistency: "native",
      draft: null,
      supportsReferenceAudio: true,
      videoModelUnresolved: false,
      videoModelError: null,
      loading: false,
    });
  });

  it("projects end-frame duration restrictions while keeping planning on the base constraint set", () => {
    const raw = caps({
      end_frame_unit_durations: {
        without_end_frame: [4, 6, 8],
        with_end_frame: [4, 6],
        excluded: { "8": "end_frame" },
        problem: null,
      },
    });
    const result = { key: "k1", contextKey: "c1", caps: raw, unresolved: false, error: null };

    const withoutEndFrame = projectModelCapabilities(result, "k1", "c1", false);
    expect(withoutEndFrame.supportedDurations).toEqual([4, 6, 8]);

    const withEndFrame = projectModelCapabilities(result, "k1", "c1", true);
    expect(withoutEndFrame.supportsReferenceAudio).toBe(true);
    expect(withEndFrame.supportsReferenceAudio).toBe(false);
    expect(withEndFrame.supportedDurations).toEqual([4, 6]);
    expect(withEndFrame.planningDurations).toEqual([4, 6, 8]);
    expect(durationOutOfRangeReason(8, withEndFrame)).toBe("end_frame");
  });

  it("keeps settled model values while marking loading=true during context-only refresh and resets on key mismatch", () => {
    const result = { key: "k1", contextKey: "c1", caps: caps({ last_frame: true }), unresolved: false, error: null };

    const staleContext = projectModelCapabilities(result, "k1", "c2", false);
    expect(staleContext.loading).toBe(true);
    expect(staleContext.lastFrame).toBe(true);

    const switchedModel = projectModelCapabilities(result, "k2", "c1", false);
    expect(switchedModel.loading).toBe(true);
    expect(switchedModel.lastFrame).toBeNull();
    expect(switchedModel.supportedDurations).toBeNull();
  });

  it("classifies out-of-range durations accurately and returns null for unknown capabilities", () => {
    const capsIn = {
      rawDurations: [4, 6, 8],
      supportedDurations: [8],
      excludedDurations: { "4": "resolution" as const, "6": "reference" as const },
    };

    expect(durationOutOfRangeReason(5, capsIn)).toBe("model");
    expect(durationOutOfRangeReason(4, capsIn)).toBe("resolution");
    expect(durationOutOfRangeReason(6, capsIn)).toBe("reference");
    expect(durationOutOfRangeReason(8, capsIn)).toBeNull();
    expect(durationOutOfRangeReason(null, capsIn)).toBeNull();
    expect(durationOutOfRangeReason(4, { ...capsIn, supportedDurations: null })).toBeNull();
    expect(
      durationOutOfRangeReason(4, { rawDurations: null, supportedDurations: [], excludedDurations: {} }),
    ).toBeNull();
  });
});

describe("useModelCapabilities hook boundaries", () => {
  beforeEach(() => {
    useAppStore.setState({ capabilitiesRevision: 0 });
    useProjectsStore.setState({ currentProjectName: null, currentProjectData: null });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("skips network requests when disabled, or with neither project nor backend", () => {
    const projectSpy = vi.spyOn(API, "getVideoCapabilities").mockResolvedValue(caps());
    const modelSpy = vi.spyOn(API, "getModelVideoCapabilities").mockResolvedValue(caps());

    const disabled = renderHook(() =>
      useModelCapabilities({ projectName: PROJECT, videoBackend: BACKEND, enabled: false }),
    );
    const empty = renderHook(() => useModelCapabilities({ videoBackend: "" }));

    expect(disabled.result.current.loading).toBe(false);
    expect(empty.result.current.loading).toBe(false);
    expect(projectSpy).not.toHaveBeenCalled();
    expect(modelSpy).not.toHaveBeenCalled();
  });

  it("queries model endpoint when no project is given, and project endpoint with context overrides otherwise", async () => {
    const modelSpy = vi.spyOn(API, "getModelVideoCapabilities").mockResolvedValue(
      caps({ duration_constraints: constraints({ uses_reference_images: true, allowed: [8] }) }),
    );
    const projectSpy = vi.spyOn(API, "getVideoCapabilities").mockResolvedValue(caps());

    const modelOnly = renderHook(() =>
      useModelCapabilities({ videoBackend: BACKEND, usesReferenceImages: true }),
    );
    await waitFor(() => expect(modelOnly.result.current.supportedDurations).toEqual([8]));
    expect(projectSpy).not.toHaveBeenCalled();
    expect(modelSpy).toHaveBeenCalledWith(BACKEND, expect.objectContaining({ usesReferenceImages: true }));

    renderHook(() =>
      useModelCapabilities({
        projectName: PROJECT,
        videoBackend: BACKEND,
        videoResolution: null,
        usesReferenceImages: true,
      }),
    );
    await waitFor(() => expect(projectSpy).toHaveBeenCalled());
    expect(projectSpy.mock.calls[0]?.[1]).toMatchObject({
      videoBackend: BACKEND,
      resolution: null,
      usesReferenceImages: true,
    });
  });

  it("marks 400/422 errors as unresolved with message while treating other failures as unknown", async () => {
    const modelSpy = vi
      .spyOn(API, "getModelVideoCapabilities")
      .mockRejectedValueOnce(new ApiRequestError("请重新选择支持参考生视频的模型", undefined, 400));
    const projectSpy = vi
      .spyOn(API, "getVideoCapabilities")
      .mockRejectedValueOnce(new ApiRequestError("无法解析视频模型", undefined, 422))
      .mockRejectedValueOnce(new TypeError("Failed to fetch"));

    const modelRejected = renderHook(() =>
      useModelCapabilities({ videoBackend: BACKEND, usesReferenceImages: true }),
    );
    await waitFor(() => expect(modelRejected.result.current.videoModelUnresolved).toBe(true));
    expect(modelRejected.result.current.videoModelError).toBe("请重新选择支持参考生视频的模型");
    expect(modelRejected.result.current.resolvedVideoBackend).toBeNull();
    expect(modelSpy).toHaveBeenCalledTimes(1);

    const first = renderHook(() => useModelCapabilities({ projectName: PROJECT }));
    await waitFor(() => expect(first.result.current.videoModelUnresolved).toBe(true));
    expect(first.result.current.videoModelError).toBe("无法解析视频模型");
    expect(first.result.current.resolvedVideoBackend).toBeNull();

    const second = renderHook(() => useModelCapabilities({ projectName: "other-project" }));
    await waitFor(() => expect(second.result.current.loading).toBe(false));
    expect(second.result.current.videoModelUnresolved).toBe(false);
    expect(second.result.current.supportedDurations).toBeNull();
    expect(projectSpy).toHaveBeenCalledTimes(2);
  });

  it("drops stale capabilities immediately on backend switch and refetches cleanly on store invalidation", async () => {
    const spy = vi.spyOn(API, "getVideoCapabilities").mockResolvedValue(caps({ last_frame: true }));
    const { result, rerender } = renderHook(
      (backend: string) => useModelCapabilities({ projectName: PROJECT, videoBackend: backend }),
      { initialProps: BACKEND },
    );
    await waitFor(() => expect(result.current.lastFrame).toBe(true));

    spy.mockResolvedValue(caps({ last_frame: false }));
    rerender("ark/seedance");
    expect(result.current.lastFrame).toBeNull();
    await waitFor(() => expect(result.current.lastFrame).toBe(false));

    spy.mockResolvedValue(caps({ last_frame: true }));
    act(() => useAppStore.getState().invalidateCapabilities());
    await waitFor(() => expect(result.current.lastFrame).toBe(true));
  });
});
