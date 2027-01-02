import { beforeEach, describe, expect, it, vi } from "vitest";
import { createDeferred } from "@/test/deferred";
import { descriptor } from "@/test/endpoints";
import { useAuthStore } from "./auth-store";
import { API } from "@/api";
import type { GetSystemConfigResponse, ProviderInfo } from "@/types";
import { useConfigStatusStore } from "./config-status-store";
import { useEndpointCatalogStore } from "./endpoint-catalog-store";

function makeConfigResponse(overrides?: Partial<GetSystemConfigResponse["settings"]>): GetSystemConfigResponse {
  return {
    settings: {
      default_video_backend: "gemini/veo-3",
      default_image_backend: "gemini/imagen-4",
      video_generate_audio: true,
      video_poll_timeout_seconds: 3600,
      agent_configured: false,
      ...overrides,
    },
    options: {
      video_backends: ["gemini/veo-3"],
      image_backends: [],
      text_backends: [],
    },
  };
}

function makeProviders(overrides?: Partial<ProviderInfo>[]): { providers: ProviderInfo[] } {
  const defaults: ProviderInfo[] = [
    {
      id: "gemini",
      display_name: "Google Gemini",
      description: "Google Gemini API",
      status: "unconfigured",
      media_types: ["image", "video"],
      capabilities: [],
      credential_count: 0,
      models: {},
    },
  ];
  if (overrides) {
    return { providers: overrides.map((o, i) => ({ ...defaults[i], ...o })) };
  }
  return { providers: defaults };
}

describe("config-status-store", () => {
  beforeEach(() => {
    useConfigStatusStore.setState(useConfigStatusStore.getInitialState(), true);
    useEndpointCatalogStore.setState(useEndpointCatalogStore.getInitialState(), true);
    vi.restoreAllMocks();
    vi.spyOn(API, "getAutoBackends").mockResolvedValue({ t2i: null, i2i: null, i2v: null, r2v: null });
    vi.spyOn(API, "getSystemConfig").mockResolvedValue(makeConfigResponse());
  });

  it("recognizes a subscription agent as the only image source", async () => {
    const config = makeConfigResponse({ default_image_backend: "agent-7/gpt-image" });
    config.options.image_backends = ["agent-7/gpt-image"];
    vi.mocked(API.getSystemConfig).mockResolvedValue(config);
    vi.spyOn(API, "getProviders").mockResolvedValue({ providers: [] });
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
    await useConfigStatusStore.getState().fetch();
    const state = useConfigStatusStore.getState();
    expect(state.availableMediaTypes).toEqual(["image"]);
    expect(state.issues.map((issue) => issue.key)).toEqual(["no-video-provider"]);
  });

  it("reports one issue per missing required media type", async () => {
    vi.spyOn(API, "getProviders").mockResolvedValue(makeProviders());
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });

    await useConfigStatusStore.getState().fetch();

    const { issues, initialized, isEmbeddedAgentConfigured } = useConfigStatusStore.getState();
    expect(initialized).toBe(true);
    expect(isEmbeddedAgentConfigured).toBe(false);
    expect(issues.find((i) => i.key === "anthropic")).toBeUndefined();
    expect(issues.find((i) => i.key === "no-video-provider")).toBeTruthy();
    expect(issues.find((i) => i.key === "no-image-provider")).toBeTruthy();
    expect(issues.some((i) => i.key.includes("text"))).toBe(false);
    expect(issues).toHaveLength(2);
  });

  it("does not require a text provider or a default text model for an embedded Agent", async () => {
    vi.mocked(API.getSystemConfig).mockResolvedValue(makeConfigResponse({ agent_configured: true }));
    vi.spyOn(API, "getProviders").mockResolvedValue(makeProviders([{ status: "ready" }]));
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
    await useConfigStatusStore.getState().fetch();
    expect(useConfigStatusStore.getState().issues).toEqual([]);
    expect(useConfigStatusStore.getState().isEmbeddedAgentConfigured).toBe(true);
  });

  it("reports no issues when all configured", async () => {
    vi.spyOn(API, "getProviders").mockResolvedValue(
      makeProviders([{ id: "gemini", display_name: "Google Gemini", status: "ready", media_types: ["image", "video", "text"], capabilities: [], credential_count: 1, models: {} }]),
    );
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
    vi.spyOn(API, "getSystemConfig").mockResolvedValue(
      makeConfigResponse({ agent_configured: true }),
    );

    await useConfigStatusStore.getState().fetch();

    const { issues, isComplete, isEmbeddedAgentConfigured } = useConfigStatusStore.getState();
    expect(issues).toHaveLength(0);
    expect(isComplete).toBe(true);
    expect(isEmbeddedAgentConfigured).toBe(true);
  });

  it("allows fetch to retry after a transient error", async () => {
    vi.spyOn(API, "getProviders")
      .mockRejectedValueOnce(new Error("temporary failure"))
      .mockResolvedValueOnce(makeProviders());
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });

    await useConfigStatusStore.getState().fetch();
    expect(useConfigStatusStore.getState().initialized).toBe(false);

    await useConfigStatusStore.getState().fetch();

    expect(API.getProviders).toHaveBeenCalledTimes(2);
    expect(useConfigStatusStore.getState().initialized).toBe(true);
    expect(useConfigStatusStore.getState().issues.length).toBeGreaterThan(0);
  });

  it("resets initialized when a later refresh fails, so stale capabilities are not trusted", async () => {
    vi.spyOn(API, "getProviders")
      .mockResolvedValueOnce(
        makeProviders([
          {
            id: "dashscope",
            display_name: "DashScope",
            status: "ready",
            media_types: ["image", "video", "text", "audio"],
            capabilities: [],
            credential_count: 1,
            models: {},
          },
        ]),
      )
      .mockRejectedValueOnce(new Error("temporary failure"));
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });

    await useConfigStatusStore.getState().fetch();
    expect(useConfigStatusStore.getState().initialized).toBe(true);
    expect(useConfigStatusStore.getState().availableMediaTypes).toContain("audio");

    await useConfigStatusStore.getState().refresh();

    expect(useConfigStatusStore.getState().initialized).toBe(false);
    expect(useConfigStatusStore.getState().availableMediaTypes).toEqual([]);
    expect(useConfigStatusStore.getState().isEmbeddedAgentConfigured).toBe(false);
  });

  it("discards cached configuration and in-flight responses on session change", async () => {
    const stale = createDeferred<ReturnType<typeof makeProviders>>();
    vi.spyOn(API, "getProviders")
      .mockResolvedValueOnce(makeProviders())
      .mockReturnValueOnce(stale.promise)
      .mockResolvedValueOnce(makeProviders([{ status: "ready" }]));
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });
    const store = useConfigStatusStore.getState();
    await store.fetch();
    const refresh = store.refresh();
    useAuthStore.setState((state) => ({ sessionVersion: state.sessionVersion + 1 }));
    const cached = useConfigStatusStore.getState().initialized;
    await store.fetch();
    stale.resolve(makeProviders());
    await refresh;
    expect(cached).toBe(false);
    expect(useConfigStatusStore.getState().availableMediaTypes).toContain("image");
  });

  it("detects audio capability from an enabled custom provider model", async () => {
    vi.spyOn(API, "getProviders").mockResolvedValue(
      makeProviders([
        {
          id: "gemini",
          display_name: "Google Gemini",
          status: "ready",
          media_types: ["image", "video", "text"],
          capabilities: [],
          credential_count: 1,
          models: {},
        },
      ]),
    );
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({
      providers: [
        {
          id: 1,
          display_name: "Local TTS",
          discovery_format: "openai",
          base_url: "http://localhost:8000/v1",
          api_key_masked: "sk-***",
          created_at: "2026-01-01T00:00:00Z",
          image_max_workers: null,
          video_max_workers: null,
          audio_max_workers: null,
          models: [
            {
              id: 1,
              model_id: "tts-1",
              display_name: "tts-1",
              endpoint: "openai-tts",
              is_default: true,
              is_enabled: true,
              resolution: null,
              qualities: [],
              multiplier: 1,
              entry_binding: null,
              matched_entry: null,
              system_capabilities: null,
              capability_overrides: null,
              path_overrides: null,
              requests: [],
            },
          ],
        },
      ],
    });
    vi.spyOn(API, "listEndpointCatalog")
      .mockRejectedValueOnce(new Error("catalog unavailable"))
      .mockResolvedValueOnce({ endpoints: [descriptor({ key: "openai-tts", media_type: "audio" })] });
    await useConfigStatusStore.getState().fetch();
    expect(useConfigStatusStore.getState().initialized).toBe(false);
    await useConfigStatusStore.getState().fetch();

    const state = useConfigStatusStore.getState();
    expect(state.availableMediaTypes).toContain("audio");
    expect(state.issues).toHaveLength(0);
  });

  it("reports audio availability without flagging it as a config issue", async () => {
    vi.spyOn(API, "getProviders").mockResolvedValue(
      makeProviders([
        {
          id: "dashscope",
          display_name: "DashScope",
          status: "ready",
          media_types: ["image", "video", "text", "audio"],
          capabilities: [],
          credential_count: 1,
          models: {},
        },
      ]),
    );
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });

    await useConfigStatusStore.getState().fetch();

    expect(useConfigStatusStore.getState().availableMediaTypes).toContain("audio");
    expect(useConfigStatusStore.getState().issues).toHaveLength(0);
  });

  it("reports audio unavailable when no ready provider supports it, still without an issue entry", async () => {
    vi.spyOn(API, "getProviders").mockResolvedValue(
      makeProviders([
        {
          id: "gemini",
          display_name: "Google Gemini",
          status: "ready",
          media_types: ["image", "video", "text"],
          capabilities: [],
          credential_count: 1,
          models: {},
        },
      ]),
    );
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });

    await useConfigStatusStore.getState().fetch();

    expect(useConfigStatusStore.getState().availableMediaTypes).not.toContain("audio");
    expect(useConfigStatusStore.getState().issues).toHaveLength(0);
  });

  it("coalesces a refresh requested while one is in flight instead of dropping it", async () => {
    const gate = createDeferred<void>();
    let providersCall = 0;
    vi.spyOn(API, "getProviders").mockImplementation(async () => {
      providersCall += 1;
      if (providersCall === 1) {
        await gate.promise;
        return makeProviders();
      }
      return makeProviders([
        {
          id: "gemini",
          display_name: "Google Gemini",
          status: "ready",
          media_types: ["image", "video", "text"],
          capabilities: [],
          credential_count: 1,
          models: {},
        },
      ]);
    });
    vi.spyOn(API, "listCustomProviders").mockResolvedValue({ providers: [] });

    const store = useConfigStatusStore.getState();
    const first = store.refresh();
    const second = store.refresh();
    expect(useConfigStatusStore.getState().pendingRefresh).toBe(true);

    gate.resolve();
    await first;
    await second;

    expect(API.getProviders).toHaveBeenCalledTimes(2);
    expect(useConfigStatusStore.getState().issues).toHaveLength(0);
    expect(useConfigStatusStore.getState().isComplete).toBe(true);
    expect(useConfigStatusStore.getState().pendingRefresh).toBe(false);
  });
});
