import { beforeEach, describe, expect, it, vi } from "vitest";
import { createDeferred } from "@/test/deferred";
import { API } from "@/api";
import type { EndpointDescriptor } from "@/types";
import { useAuthStore } from "./auth-store";
import { useEndpointCatalogStore } from "./endpoint-catalog-store";

const FIXTURE: EndpointDescriptor[] = [
  {
    key: "openai-chat",
    media_type: "text",
    family: "openai",
    kind: "python",
    source: "builtin",
    display_name: null,
    display_name_key: "endpoint_openai_chat_display",
    request_method: "POST",
    request_path_template: "/v1/chat/completions",
    image_capabilities: null,
    end_image_capable: false,
    size_fixed: false,
    duration_fixed: false,
    duration_frame_rate_missing: false,
    duration_tier_empty: false,
    native_resolution: null,
    requests: [],
  },
  {
    key: "newapi-video",
    media_type: "video",
    family: "newapi",
    kind: "declarative",
    source: "builtin",
    display_name: "NewAPI Video",
    display_name_key: "",
    request_method: "POST",
    request_path_template: "/v1/video/generations",
    image_capabilities: null,
    end_image_capable: true,
    size_fixed: false,
    duration_fixed: false,
    duration_frame_rate_missing: false,
    duration_tier_empty: false,
    native_resolution: null,
    requests: [],
  },
  {
    key: "openai-images",
    media_type: "image",
    family: "openai",
    kind: "python",
    source: "builtin",
    display_name: null,
    display_name_key: "endpoint_openai_images_display",
    request_method: "POST",
    request_path_template: "/v1/images/{generations,edits}",
    image_capabilities: ["text_to_image", "image_to_image"],
    end_image_capable: false,
    size_fixed: false,
    duration_fixed: false,
    duration_frame_rate_missing: false,
    duration_tier_empty: false,
    native_resolution: null,
    requests: [],
  },
  {
    key: "openai-images-generations",
    media_type: "image",
    family: "openai",
    kind: "python",
    source: "builtin",
    display_name: null,
    display_name_key: "endpoint_openai_images_generations_display",
    request_method: "POST",
    request_path_template: "/v1/images/generations",
    image_capabilities: ["text_to_image"],
    end_image_capable: false,
    size_fixed: false,
    duration_fixed: false,
    duration_frame_rate_missing: false,
    duration_tier_empty: false,
    native_resolution: null,
    requests: [],
  },
  {
    key: "openai-images-edits",
    media_type: "image",
    family: "openai",
    kind: "python",
    source: "builtin",
    display_name: null,
    display_name_key: "endpoint_openai_images_edits_display",
    request_method: "POST",
    request_path_template: "/v1/images/edits",
    image_capabilities: ["image_to_image"],
    end_image_capable: false,
    size_fixed: false,
    duration_fixed: false,
    duration_frame_rate_missing: false,
    duration_tier_empty: false,
    native_resolution: null,
    requests: [],
  },
];

describe("endpoint-catalog-store", () => {
  beforeEach(() => {
    useEndpointCatalogStore.setState(useEndpointCatalogStore.getInitialState(), true);
    vi.restoreAllMocks();
  });

  it("fetch populates endpoints + derives maps", async () => {
    vi.spyOn(API, "listEndpointCatalog").mockResolvedValue({ endpoints: FIXTURE });

    await useEndpointCatalogStore.getState().fetch();

    const s = useEndpointCatalogStore.getState();
    expect(s.initialized).toBe(true);
    expect(s.endpoints).toEqual(FIXTURE);
    expect(s.endpointToMediaType).toEqual({
      "openai-chat": "text",
      "newapi-video": "video",
      "openai-images": "image",
      "openai-images-generations": "image",
      "openai-images-edits": "image",
    });
    expect(s.endpointPaths["openai-chat"]).toEqual({ method: "POST", path: "/v1/chat/completions" });
    expect(s.endpointPaths["openai-images-edits"]).toEqual({ method: "POST", path: "/v1/images/edits" });
  });

  it("derives endpointToImageCapabilities from catalog", async () => {
    vi.spyOn(API, "listEndpointCatalog").mockResolvedValue({ endpoints: FIXTURE });

    await useEndpointCatalogStore.getState().fetch();

    const map = useEndpointCatalogStore.getState().endpointToImageCapabilities;
    expect(map["openai-images"]).toEqual(["text_to_image", "image_to_image"]);
    expect(map["openai-images-generations"]).toEqual(["text_to_image"]);
    expect(map["openai-images-edits"]).toEqual(["image_to_image"]);
    expect(map["openai-chat"]).toBeUndefined();
    expect(map["newapi-video"]).toBeUndefined();
  });

  it("derives endpointToEndImageCapable for every endpoint", async () => {
    vi.spyOn(API, "listEndpointCatalog").mockResolvedValue({ endpoints: FIXTURE });

    await useEndpointCatalogStore.getState().fetch();

    const map = useEndpointCatalogStore.getState().endpointToEndImageCapable;
    expect(map["newapi-video"]).toBe(true);
    expect(map["openai-chat"]).toBe(false);
    expect(map["openai-images"]).toBe(false);
    expect(Object.keys(map)).toHaveLength(FIXTURE.length);
  });

  it("fetch short-circuits after initialized", async () => {
    const spy = vi.spyOn(API, "listEndpointCatalog").mockResolvedValue({ endpoints: FIXTURE });

    await useEndpointCatalogStore.getState().fetch();
    await useEndpointCatalogStore.getState().fetch();

    expect(spy).toHaveBeenCalledTimes(1);
  });

  it("shares ordinary reads but waits for a catalog read started after each write", async () => {
    const old = createDeferred<{ endpoints: EndpointDescriptor[] }>();
    const first = createDeferred<{ endpoints: EndpointDescriptor[] }>();
    const spy = vi.spyOn(API, "listEndpointCatalog")
      .mockReturnValueOnce(old.promise)
      .mockReturnValueOnce(first.promise)
      .mockResolvedValue({ endpoints: FIXTURE });
    const { fetch, refresh, refreshAfterWrite } = useEndpointCatalogStore.getState();

    const opening = Promise.all([fetch(), fetch(), refresh()]);
    const saved = refreshAfterWrite("openai-chat");
    expect(spy).toHaveBeenCalledTimes(1);
    old.resolve({ endpoints: [] });
    await opening;
    expect(spy).toHaveBeenCalledTimes(2);

    const next = refreshAfterWrite("newapi-video");
    first.resolve({ endpoints: [FIXTURE[0]] });
    expect(await saved).toBe(true);
    expect(useEndpointCatalogStore.getState().endpointToMediaType["openai-chat"]).toBe("text");
    expect(await next).toBe(true);
    expect(useEndpointCatalogStore.getState().endpointToMediaType["newapi-video"]).toBe("video");
    expect(spy).toHaveBeenCalledTimes(3);
  });

  it("keeps the next session's catalog read in flight when the previous one finishes", async () => {
    const old = createDeferred<{ endpoints: EndpointDescriptor[] }>();
    const current = createDeferred<{ endpoints: EndpointDescriptor[] }>();
    vi.spyOn(API, "listEndpointCatalog").mockReturnValueOnce(old.promise).mockReturnValueOnce(current.promise);
    const { refresh, refreshAfterWrite } = useEndpointCatalogStore.getState();
    const previous = refreshAfterWrite("openai-chat");
    useAuthStore.setState((s) => ({ sessionVersion: s.sessionVersion + 1 }));
    const opening = refresh();

    old.resolve({ endpoints: [FIXTURE[0]] });
    const delivered = await previous;
    const pending = useEndpointCatalogStore.getState();
    const shared = refresh();
    current.resolve({ endpoints: [FIXTURE[1]] });
    await Promise.all([opening, shared]);
    expect(delivered).toBe(false);
    expect(pending).toMatchObject({ endpoints: [], loading: true });
    expect(API.listEndpointCatalog).toHaveBeenCalledTimes(2);
    expect(useEndpointCatalogStore.getState()).toMatchObject({ endpoints: [FIXTURE[1]], loading: false });
  });

  it("retries on reopening the model picker if the post-write read failed", async () => {
    vi.spyOn(API, "listEndpointCatalog")
      .mockResolvedValueOnce({ endpoints: [FIXTURE[0]] })
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue({ endpoints: FIXTURE });
    const { fetch, refreshAfterWrite } = useEndpointCatalogStore.getState();

    await fetch();
    expect(await refreshAfterWrite("newapi-video")).toBe(false);
    expect(useEndpointCatalogStore.getState().endpoints).toEqual([FIXTURE[0]]);
    await fetch();
    expect(useEndpointCatalogStore.getState().endpointToMediaType["newapi-video"]).toBe("video");
  });

  it("fetch keeps initialized=false on transient error so it can retry", async () => {
    vi.spyOn(API, "listEndpointCatalog")
      .mockRejectedValueOnce(new Error("boom"))
      .mockResolvedValueOnce({ endpoints: FIXTURE });

    await useEndpointCatalogStore.getState().fetch();
    expect(useEndpointCatalogStore.getState().initialized).toBe(false);

    await useEndpointCatalogStore.getState().fetch();
    expect(useEndpointCatalogStore.getState().initialized).toBe(true);
    expect(useEndpointCatalogStore.getState().endpoints).toEqual(FIXTURE);
  });
});
