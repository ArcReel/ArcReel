import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  AgentFailureError,
  API,
  ApiRequestError,
  ConflictError,
  ReferenceProjectionError,
  ScriptEditCommandError,
  SpeechAdmissionError,
} from "@/api";
import { apiTransport } from "@/api/transport";
import i18n from "@/i18n";
import { useProjectsStore } from "@/stores/projects-store";
import { clearToken, setToken } from "@/utils/auth";
import { flushStream, stubSseFetch } from "@/test/fakeSseFetch";

type JsonResponseOptions = {
  ok?: boolean;
  status?: number;
  statusText?: string;
  jsonData?: unknown;
  jsonError?: Error;
  textData?: string;
  blobData?: Blob;
  headers?: HeadersInit;
};

function mockResponse(options: JsonResponseOptions = {}): Response {
  const {
    ok = true,
    status = ok ? 200 : 400,
    statusText = "OK",
    jsonData = {},
    jsonError,
    textData = "",
    blobData = new Blob(),
    headers = {},
  } = options;

  return {
    ok,
    status,
    statusText,
    headers: new Headers(headers),
    json: jsonError
      ? vi.fn().mockRejectedValue(jsonError)
      : vi.fn().mockResolvedValue(jsonData),
    text: vi.fn().mockResolvedValue(textData),
    blob: vi.fn().mockResolvedValue(blobData),
  } as unknown as Response;
}

describe("API", () => {
  it("serializes object storage connection identity and acknowledged losses", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async () => Response.json({}));
    vi.stubGlobal("fetch", fetchMock);
    const root = "/api/v1/object-storage/connection";
    const run = { mode: "delete" as const, expected_connection_id: 17, delete_remote_objects: false };
    const save = { expected_connection_id: 17, region: "region", bucket: "bucket", endpoint: "https://storage.example" };
    const create = { ...save, expected_connection_id: null };
    await API.saveObjectStorageConnection(create);
    await API.saveObjectStorageConnection(save);
    await API.deleteObjectStorageConnection(false, { expectedConnectionId: 17, resetNewImageTarget: true });
    await API.cancelObjectStorageRelocation(17);
    await API.runObjectStorageRelocation(run);
    await API.forceDisconnectObjectStorage(17, ["holder:item:path:digest"]);
    const requests = fetchMock.mock.calls.map(([url, init]) => ({
      url, method: init?.method, body: init?.body && JSON.parse(String(init.body)),
    }));
    expect(requests).toEqual([
      { url: root, method: "PUT", body: create },
      { url: root, method: "PUT", body: save },
      { url: `${root}?delete_remote_objects=false&expected_connection_id=17&reset_new_image_target=true`, method: "DELETE", body: undefined },
      { url: `${root}/relocation/cancel`, method: "POST", body: { expected_connection_id: 17 } },
      { url: `${root}/relocation/run`, method: "POST", body: run },
      { url: `${root}/relocation/force-disconnect`, method: "POST", body: {
        confirm: true, expected_connection_id: 17, acknowledged_unrecoverable_keys: ["holder:item:path:digest"],
      } },
    ]);
  });

  beforeEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    useProjectsStore.setState({ currentScripts: {} });
  });

  it.each([
    [undefined, "/api/v1/projects/demo%20project/characters/Hero%20One/prompt-preview"],
    ["Silver Cape", "/api/v1/projects/demo%20project/characters/Hero%20One/derivatives/Silver%20Cape/prompt-preview"],
  ])("posts the asset draft to the encoded preview path (%s)", async (derivativeName, expectedUrl) => {
    const body = { text: "最终文本", unavailable: null, is_text_form: true, warnings: [] };
    const fetchMock = vi.fn().mockResolvedValue(mockResponse({ jsonData: body }));
    vi.stubGlobal("fetch", fetchMock);
    const signal = new AbortController().signal;
    const result = await API.previewAssetPrompt("demo project", "character", "Hero One", "草稿", { signal, derivativeName });

    expect(result).toEqual(body);
    expect(fetchMock).toHaveBeenCalledWith(expectedUrl, expect.objectContaining({
      method: "POST", body: JSON.stringify({ description: "草稿" }), signal,
    }));
  });

  describe("request", () => {
    it("returns parsed JSON and applies default JSON header", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        mockResponse({ jsonData: { ok: true } }),
      );
      vi.stubGlobal("fetch", fetchMock);

      const result = await API.request("/projects");

      expect(result).toEqual({ ok: true });
      expect(fetchMock).toHaveBeenCalledWith("/api/v1/projects", expect.objectContaining({
        headers: expect.any(Headers),
      }));
      const headers = fetchMock.mock.calls[0][1].headers as Headers;
      expect(headers.get("Content-Type")).toBe("application/json");
    });

    it("throws backend detail for failed request", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        mockResponse({
          ok: false,
          jsonData: { detail: "boom" },
          statusText: "Bad Request",
        }),
      );
      vi.stubGlobal("fetch", fetchMock);

      await expect(API.request("/projects")).rejects.toThrow("boom");
    });

    it("surfaces the product-language summary and keeps technical detail in a separate diagnostic", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        mockResponse({
          ok: false,
          jsonData: {
            detail: "脚本结构校验失败，请检查后重试",
            diagnostic: "scenes[0].shots must be a list",
          },
          statusText: "Unprocessable Content",
        }),
      );
      vi.stubGlobal("fetch", fetchMock);

      const error = await API.request("/projects/demo/shots/E1S01").catch((e: unknown) => e);

      expect(error).toBeInstanceOf(ApiRequestError);
      expect((error as ApiRequestError).message).toBe("脚本结构校验失败，请检查后重试");
      expect((error as ApiRequestError).diagnostic).toBe("scenes[0].shots must be a list");
    });

    it("leaves diagnostic undefined when the backend does not attach one", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        mockResponse({
          ok: false,
          jsonData: { detail: "项目不存在" },
          statusText: "Not Found",
        }),
      );
      vi.stubGlobal("fetch", fetchMock);

      const error = await API.request("/projects/missing").catch((e: unknown) => e);

      expect((error as ApiRequestError).diagnostic).toBeUndefined();
    });

    it("keeps the backend message of a structured error envelope", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        mockResponse({
          ok: false,
          jsonData: {
            detail: {
              code: "ref_batch_empty_selection",
              message: "批量生成需要至少选择一个视频单元",
              unit_ids: ["E1U2"],
            },
          },
          statusText: "Service Unavailable",
        }),
      );
      vi.stubGlobal("fetch", fetchMock);

      await expect(API.request("/projects")).rejects.toThrow("批量生成需要至少选择一个视频单元");
    });

    it("falls back to statusText when error response is not JSON", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        mockResponse({
          ok: false,
          statusText: "Service Unavailable",
          jsonError: new Error("not json"),
        }),
      );
      vi.stubGlobal("fetch", fetchMock);

      await expect(API.request("/projects")).rejects.toThrow("Service Unavailable");
    });

    it("preserves a structured Agent startup failure observation", async () => {
      const failure = {
        version: 1,
        phase: "startup" as const,
        timestamp: "2026-07-23T01:02:03Z",
        project_name: "demo",
        session_id: null,
        summary: {
          source: "local_exception",
          type: "NotImplementedError",
          message: null,
        },
        raw: {
          exception_chain: [{ type: "NotImplementedError", message: "", vendor_field: "keep-me" }],
          sdk_stderr: "stderr evidence",
        },
      };
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(
        mockResponse({
          ok: false,
          status: 502,
          statusText: "Bad Gateway",
          jsonData: {
            detail: {
              code: "agent_startup_failed",
              message: "Agent 启动失败",
              failure,
            },
          },
        }),
      ));

      const error: AgentFailureError = await API.sendAssistantMessage("demo", "hello").catch((e) => e);

      expect(error).toBeInstanceOf(AgentFailureError);
      expect(error.message).toBe("Agent 启动失败");
      expect(error.code).toBe("agent_startup_failed");
      expect(error.failure).toEqual(failure);
    });

    it("preserves and presents a structured speech admission blocker", async () => {
      useProjectsStore.setState({
        currentScripts: { "episode_1.json": { episode: 1, video_units: [{ unit_id: "E1U5" }, { unit_id: "E1U2" }] } as never },
      });
      const admission = {
        allowed: false as const,
        unit_id: "E1U2",
        mode: null,
        problems: [{
          code: "needs_replan" as const,
          unit_id: "E1U2",
          locations: [{ path: ["needs_replan"], line: null }],
          reason: "unit_marked_needs_replan",
          action: "replan_unit",
        }, {
          code: "mixed_speech" as const,
          unit_id: "E1U2",
          locations: [
            { path: ["utterances", 0, "text"], line: null },
            { path: ["utterances", 1, "text"], line: null },
          ],
          reason: "character_and_narrator_mixed",
          action: "replan_unit",
        }],
      };
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(
        mockResponse({ ok: false, status: 409, jsonData: { detail: admission } }),
      ));

      const error: SpeechAdmissionError = await API.generateVideo(
        "demo",
        "E1U2",
        "vid",
        "episode_1.json",
      ).catch((e) => e);

      expect(error).toBeInstanceOf(SpeechAdmissionError);
      expect(error.admission).toEqual(admission);
      expect(error.message).toContain("视频单元 2 在 utterances.0.text, utterances.1.text 同时包含角色台词和旁白");
      expect(error.message).not.toContain("U2");
    });

    it("preserves the shared script-edit result from compatibility endpoints", async () => {
      const result = {
        success: false,
        script: "episode_1.json",
        episode: 1,
        before_revision: `sha256-v1:${"0".repeat(64)}`,
        revision: `sha256-v1:${"0".repeat(64)}`,
        affected_ids: [],
        problems: [{
          code: "mixed_speech",
          operation_index: 2,
          unit_id: "E1S01",
          locations: [{ path: ["utterances", 0, "text"], line: null }],
          reason: "character_and_narrator_mixed",
          next_action: "replan_unit",
        }],
      };
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(
        mockResponse({ ok: false, status: 409, jsonData: { detail: result } }),
      ));

      const error: ScriptEditCommandError = await API.updateScene("demo", "E1S01", "episode_1.json", {
        note: "keep",
      }).catch((e) => e);

      expect(error).toBeInstanceOf(ScriptEditCommandError);
      expect(error.result).toEqual(result);
    });

    it("preserves a structured reference request projection blocker", async () => {
      const projection = {
        allowed: false as const,
        kind: "reference_request_projection" as const,
        unit_id: "E1U1",
        problems: [
          {
            code: "video_reference_images_exceeded",
            blocking: true,
            unit_id: "E1U1",
            locations: [{ path: ["references"], line: null }],
            params: { count: 4, limit: 3, names: "张三", model: "m" },
            action: "review_reference_selection",
            message: "请减少参考图",
          },
          {
            code: "reference_asset_missing",
            blocking: true,
            unit_id: "E1U1",
            locations: [{ path: ["references"], line: null }],
            params: { missing: [["character", "张三"]] },
            action: "repair_reference_assets",
            message: "参考图缺失",
          },
        ],
      };
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(
        mockResponse({ ok: false, status: 400, jsonData: { detail: projection } }),
      ));

      const call = API.precheckReferenceVideoDuration("demo", 1, "E1U1");
      await expect(call).rejects.toBeInstanceOf(ReferenceProjectionError);
      await expect(call).rejects.toMatchObject({ message: "请减少参考图", projection });
    });

    it("clears auth and redirects on unauthorized responses", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        mockResponse({
          ok: false,
          status: 401,
          statusText: "Unauthorized",
        }),
      );
      vi.stubGlobal("fetch", fetchMock);
      const clearTokenMock = vi.spyOn(await import("@/utils/auth"), "clearToken");
      const location = { href: "", pathname: "/app", search: "", hash: "" };
      vi.stubGlobal("location", location);

      await expect(API.request("/projects")).rejects.toThrow("认证已过期，请重新登录");

      expect(clearTokenMock).toHaveBeenCalledTimes(1);
      expect(location.href).toBe("/login");
    });

    it("appends the current /app path as ?from when redirecting on 401", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        mockResponse({ ok: false, status: 401, statusText: "Unauthorized" }),
      );
      vi.stubGlobal("fetch", fetchMock);
      const location = { href: "", pathname: "/app/projects/demo", search: "", hash: "" };
      vi.stubGlobal("location", location);

      await expect(API.request("/projects")).rejects.toThrow("认证已过期，请重新登录");

      expect(location.href).toBe("/login?from=%2Fapp%2Fprojects%2Fdemo");
    });
  });

  describe("video capabilities wrappers", () => {
    it("encodes the constraint context and never sends an episode", async () => {
      const requestSpy = vi.spyOn(API, "request").mockResolvedValue({} as never);

      await API.getVideoCapabilities("a b");
      await API.getVideoCapabilities("demo", {
        videoBackend: "gemini/veo-3",
        resolution: "1080p",
        usesReferenceImages: true,
      });
      await API.getVideoCapabilities("demo", { resolution: null, usesReferenceImages: false });
      await API.getModelVideoCapabilities("ark/seedance");
      await API.getModelVideoCapabilities("ark/seedance", { resolution: "720p" });

      const paths = requestSpy.mock.calls.map(([path]) => path);
      expect(paths).toEqual([
        "/projects/a%20b/video-capabilities",
        "/projects/demo/video-capabilities?video_backend=gemini%2Fveo-3&resolution=1080p&uses_reference_images=true",
        "/projects/demo/video-capabilities?resolution=&uses_reference_images=false",
        "/providers/video-capabilities?video_backend=ark%2Fseedance",
        "/providers/video-capabilities?video_backend=ark%2Fseedance&resolution=720p",
      ]);
      for (const path of paths) expect(path).not.toContain("episode");
    });
  });

  describe("request-based wrappers", () => {
    it("rejects unsupported project mode updates before sending the request", async () => {
      const requestSpy = vi
        .spyOn(apiTransport, "request")
        .mockResolvedValue({ success: true } as never);

      await expect(
        API.updateProject("demo", { content_mode: "drama" } as never),
      ).rejects.toThrow("项目创建后不支持修改 content_mode");
      expect(requestSpy).not.toHaveBeenCalled();
    });
    it("appends the thumbnail width after the version, with or without a fingerprint", () => {
      expect(API.getFileUrl("demo", "storyboards/E1S1.png", 1712345678901, { width: 320 })).toBe(
        "/api/v1/files/demo/storyboards/E1S1.png?v=1712345678901&w=320",
      );
      expect(API.getFileUrl("demo", "storyboards/E1S1.png", null, { width: 160 })).toBe(
        "/api/v1/files/demo/storyboards/E1S1.png?w=160",
      );
      expect(API.getFileUrl("demo", "storyboards/E1S1.png", 7, {})).toBe(
        "/api/v1/files/demo/storyboards/E1S1.png?v=7",
      );
    });

    it("builds static file and stream urls", () => {
      expect(API.getFileUrl("my project", "source/a.txt", null)).toBe(
        "/api/v1/files/my%20project/source/a.txt",
      );
      expect(API.getFileUrl("my project", "source/a.txt", "")).toBe(
        "/api/v1/files/my%20project/source/a.txt",
      );
      expect(API.getFileUrl("my project", "source/a.txt", 3)).toBe(
        "/api/v1/files/my%20project/source/a.txt?v=3",
      );
      expect(API.getAssistantEntriesStreamUrl("demo", "session-1")).toBe(
        "/api/v1/projects/demo/assistant/sessions/session-1/entries/stream",
      );
      expect(API.getAssistantEntriesStreamUrl("demo", "session-1", 7)).toBe(
        "/api/v1/projects/demo/assistant/sessions/session-1/entries/stream?after=7",
      );
    });
  });

  describe("fetch-based wrappers", () => {
    it("passes cancellation through the stale market refresh wrapper", async () => {
      const request = vi.spyOn(apiTransport, "request").mockResolvedValue({ sources: [] } as never);
      const controller = new AbortController();

      await API.refreshMarketSources({ staleOnly: true, signal: controller.signal });

      expect(request).toHaveBeenCalledWith("/market/refresh?stale_only=true", {
        method: "POST",
        signal: controller.signal,
      });
    });

    it("lists market entries of a type and fetches entry icons as blobs keyed by version", async () => {
      const blob = new Blob(["png"], { type: "image/png" });
      const fetchMock = vi
        .fn()
        .mockResolvedValueOnce(mockResponse({ jsonData: { entries: [], app_version: "0.30.0" } }))
        .mockResolvedValueOnce(mockResponse({ blobData: blob }));
      vi.stubGlobal("fetch", fetchMock);

      await expect(API.listMarketEntries()).resolves.toEqual({ entries: [], app_version: "0.30.0" });
      await expect(API.getMarketEntryIcon(3, "kling-master", "1.0.0+b")).resolves.toBe(blob);

      expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/market/entries?type=endpoint");
      expect(fetchMock.mock.calls[1][0]).toBe(
        "/api/v1/market/sources/3/entries/kling-master/icon?v=1.0.0%2Bb",
      );
    });

    it("throws when a market entry icon cannot be fetched", async () => {
      vi.stubGlobal(
        "fetch",
        vi.fn().mockResolvedValue(mockResponse({ ok: false, status: 502, jsonData: { detail: "无法取回" } })),
      );

      await expect(API.getMarketEntryIcon(3, "kling-master", "1.0.0")).rejects.toThrow("无法取回");
    });

    it("uploads files via multipart form and returns JSON", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        mockResponse({ jsonData: { success: true, path: "p", url: "u" } }),
      );
      vi.stubGlobal("fetch", fetchMock);

      const file = new File(["hello"], "demo.txt", { type: "text/plain" });
      const result = await API.uploadFile("my project", "source", file, "x y");

      expect(result).toEqual({ success: true, path: "p", url: "u" });
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(fetchMock.mock.calls[0][0]).toBe(
        "/api/v1/projects/my%20project/upload/source?name=x%20y",
      );
      expect((fetchMock.mock.calls[0][1] as RequestInit).method).toBe("POST");
      expect((fetchMock.mock.calls[0][1] as RequestInit).body).toBeInstanceOf(FormData);
    });

    it("registers whole-source uploads at a position and per-episode uploads by role", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        mockResponse({ jsonData: { success: true, path: "source/a.txt", filename: "a.txt" } }),
      );
      vi.stubGlobal("fetch", fetchMock);
      const file = new File(["hello"], "a.txt", { type: "text/plain" });

      await API.uploadFile("demo", "source", file, null, { role: "whole_source", onConflict: "rename", insertAt: 0 });
      await API.uploadFile("demo", "source", file, null, { role: "episode" });

      expect(fetchMock.mock.calls[0][0]).toBe(
        "/api/v1/projects/demo/upload/source?on_conflict=rename&role=whole_source&insert_at=0",
      );
      expect(fetchMock.mock.calls[1][0]).toBe("/api/v1/projects/demo/upload/source?role=episode");
    });

    it("falls back to messages in the current language when the server gives no reason", async () => {
      await i18n.changeLanguage("en");
      try {
        vi.stubGlobal("fetch", vi.fn().mockResolvedValue(mockResponse({ ok: false, status: 500, jsonData: {} })));
        await expect(API.request("/projects")).rejects.toThrow("Request failed");
        await expect(API.uploadFile("demo", "source", new File(["x"], "a.txt"))).rejects.toThrow("Upload failed");

        vi.stubGlobal(
          "fetch",
          vi.fn().mockResolvedValue(mockResponse({ ok: false, status: 400, jsonData: { detail: { code: "x" } } })),
        );
        await expect(API.importProject(new File(["zip"], "demo.zip"))).rejects.toMatchObject({
          message: "Import failed",
          detail: "Import failed",
        });
      } finally {
        await i18n.changeLanguage("zh");
      }
    });

    it("throws detail when upload fails", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        mockResponse({
          ok: false,
          statusText: "Bad Request",
          jsonData: { detail: "上传失败" },
        }),
      );
      vi.stubGlobal("fetch", fetchMock);
      const file = new File(["hello"], "demo.txt", { type: "text/plain" });

      await expect(API.uploadFile("demo", "source", file)).rejects.toThrow("上传失败");
    });

    it.each(["character", "character_audio_ref"])("reports asset occupancy for %s uploads", async (uploadType) => {
      vi.stubGlobal(
        "fetch",
        vi.fn().mockResolvedValue(
          mockResponse({ ok: false, status: 409, jsonData: { code: "asset_resource_busy", detail: "server fallback" } }),
        ),
      );

      await expect(API.uploadFile("demo", uploadType, new File(["content"], "asset"), "Alice"))
        .rejects.toMatchObject({ status: 409, message: i18n.t("errors:asset_resource_busy") });
    });

    it("uploads shot media via multipart form and returns fingerprints", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        mockResponse({
          jsonData: {
            success: true,
            path: "storyboards/scene_E1S01.png",
            version: 2,
            asset_fingerprints: { "storyboards/scene_E1S01.png": 2 },
          },
        }),
      );
      vi.stubGlobal("fetch", fetchMock);

      const file = new File(["img"], "board.png", { type: "image/png" });
      const result = await API.uploadShotMedia(
        "my project",
        "scripts/ep 1.json",
        "E1S01",
        "storyboard",
        file,
      );

      expect(result.version).toBe(2);
      expect(result.asset_fingerprints["storyboards/scene_E1S01.png"]).toBe(2);
      expect(fetchMock.mock.calls[0][0]).toBe(
        "/api/v1/projects/my%20project/shots/E1S01/upload/storyboard?script_file=scripts%2Fep%201.json",
      );
      expect((fetchMock.mock.calls[0][1] as RequestInit).method).toBe("POST");
      expect((fetchMock.mock.calls[0][1] as RequestInit).body).toBeInstanceOf(FormData);
    });

    it("uploads reference unit video and throws detail on failure", async () => {
      const fetchMock = vi
        .fn()
        .mockResolvedValueOnce(
          mockResponse({
            jsonData: {
              success: true,
              path: "reference_videos/unit-1.mp4",
              version: 1,
              asset_fingerprints: { "reference_videos/unit-1.mp4": 1 },
            },
          }),
        )
        .mockResolvedValueOnce(
          mockResponse({
            ok: false,
            statusText: "Bad Request",
            jsonData: { detail: "不支持的视频格式" },
          }),
        );
      vi.stubGlobal("fetch", fetchMock);
      const file = new File(["vid"], "clip.mp4", { type: "video/mp4" });

      const result = await API.uploadReferenceUnitVideo("demo", 1, "unit-1", file);
      expect(result.path).toBe("reference_videos/unit-1.mp4");
      expect(fetchMock.mock.calls[0][0]).toBe(
        "/api/v1/projects/demo/reference-videos/episodes/1/units/unit-1/upload-video",
      );
      expect((fetchMock.mock.calls[0][1] as RequestInit).body).toBeInstanceOf(FormData);

      await expect(API.uploadReferenceUnitVideo("demo", 1, "unit-1", file)).rejects.toThrow(
        "不支持的视频格式",
      );
    });

    it("handles source text APIs", async () => {
      const fetchMock = vi
        .fn()
        .mockResolvedValueOnce(mockResponse({ textData: "source content" }))
        .mockResolvedValueOnce(
          mockResponse({ jsonData: { success: true }, statusText: "OK" }),
        );
      vi.stubGlobal("fetch", fetchMock);

      await expect(API.getSourceContent("demo", "source.txt")).resolves.toBe(
        "source content",
      );
      await expect(API.deleteSourceFile("demo", "source.txt")).resolves.toEqual({
        success: true,
      });
      expect(fetchMock).toHaveBeenNthCalledWith(
        2,
        "/api/v1/projects/demo/source/source.txt",
        expect.objectContaining({ method: "DELETE" }),
      );
    });

    it("falls back to status text in text endpoint errors", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        mockResponse({
          ok: false,
          statusText: "Not Found",
          jsonError: new Error("invalid json"),
        }),
      );
      vi.stubGlobal("fetch", fetchMock);

      await expect(API.getSourceContent("demo", "missing.txt")).rejects.toThrow(
        "Not Found",
      );
    });

    it("uploads style image using multipart form", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        mockResponse({
          jsonData: {
            success: true,
            style_image: "image.png",
            style_description: "style",
            url: "/x",
          },
        }),
      );
      vi.stubGlobal("fetch", fetchMock);
      const file = new File(["img"], "style.png", { type: "image/png" });

      const res = await API.uploadStyleImage("demo", file);
      expect(res.success).toBe(true);
      expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/projects/demo/style-image");
      expect((fetchMock.mock.calls[0][1] as RequestInit).method).toBe("POST");
    });

    it("imports project via multipart form and preserves structured errors", async () => {
      const fetchMock = vi
        .fn()
        .mockResolvedValueOnce(
          mockResponse({
            jsonData: {
              success: true,
              project_name: "demo",
              project: {
                title: "Demo",
                content_mode: "narration",
                style: "Anime",
                episodes: [],
                characters: {},
                scenes: {},
                props: {},
              },
              warnings: [],
              conflict_resolution: "none",
              diagnostics: {
                auto_fixed: [],
                warnings: [],
              },
            },
          }),
        )
        .mockResolvedValueOnce(
          mockResponse({
            ok: false,
            statusText: "Bad Request",
            jsonData: {
              detail: "导入包校验失败",
              errors: ["缺少 project.json", "缺少 scripts/episode_1.json"],
              warnings: ["发现未识别的附加文件/目录：extra"],
              diagnostics: {
                blocking: [
                  { code: "validation_error", message: "缺少 project.json" },
                  { code: "validation_error", message: "缺少 scripts/episode_1.json" },
                ],
                auto_fixable: [
                  { code: "missing_clues_field", message: "segments[0]: 补全缺失字段 clues_in_segment" },
                ],
                warnings: [
                  { code: "validation_warning", message: "发现未识别的附加文件/目录：extra" },
                ],
              },
            },
          }),
        );
      vi.stubGlobal("fetch", fetchMock);

      const file = new File(["zip"], "demo.zip", { type: "application/zip" });
      const result = await API.importProject(file, "overwrite");
      expect(result.project_name).toBe("demo");

      await expect(API.importProject(file)).rejects.toMatchObject({
        message: "导入包校验失败",
        detail: "导入包校验失败",
        errors: ["缺少 project.json", "缺少 scripts/episode_1.json"],
        warnings: ["发现未识别的附加文件/目录：extra"],
        diagnostics: {
          blocking: [
            { code: "validation_error", message: "缺少 project.json" },
            { code: "validation_error", message: "缺少 scripts/episode_1.json" },
          ],
          auto_fixable: [
            { code: "missing_clues_field", message: "segments[0]: 补全缺失字段 clues_in_segment" },
          ],
          warnings: [
            { code: "validation_warning", message: "发现未识别的附加文件/目录：extra" },
          ],
        },
      });

      expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/projects/import");
      expect((fetchMock.mock.calls[0][1] as RequestInit).method).toBe("POST");
      expect((fetchMock.mock.calls[0][1] as RequestInit).body).toBeInstanceOf(FormData);
    });

    it("preserves conflict metadata for secondary confirmation", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        mockResponse({
          ok: false,
          status: 409,
          statusText: "Conflict",
          jsonData: {
            detail: "检测到项目编号冲突",
            errors: ["项目编号 'demo' 已存在"],
            warnings: [],
            conflict_project_name: "demo",
            diagnostics: {
              blocking: [],
              auto_fixable: [],
              warnings: [],
            },
          },
        }),
      );
      vi.stubGlobal("fetch", fetchMock);

      await expect(
        API.importProject(new File(["zip"], "demo.zip", { type: "application/zip" }))
      ).rejects.toMatchObject({
        message: "检测到项目编号冲突",
        status: 409,
        conflict_project_name: "demo",
      });
    });

    it("carries the upgrade report that needs confirmation and resubmits with the confirmation", async () => {
      const report = { schema_version: 2, adjusted: [], skipped: [] };
      const fetchMock = vi.fn().mockResolvedValue(
        mockResponse({
          ok: false,
          status: 409,
          statusText: "Conflict",
          jsonData: {
            detail: "导入包升级时调整了部分内容，请确认后再导入",
            errors: [],
            warnings: [],
            confirmation_required: true,
            migration_report: report,
            episodes: [{ episode: 1, title: "雨夜" }],
            diagnostics: { blocking: [], auto_fixable: [], warnings: [] },
          },
        }),
      );
      vi.stubGlobal("fetch", fetchMock);
      const file = new File(["zip"], "demo.zip", { type: "application/zip" });

      await expect(API.importProject(file)).rejects.toMatchObject({
        status: 409,
        confirmation_required: true,
        migration_report: report,
        migration_report_episodes: [{ episode: 1, title: "雨夜" }],
      });
      expect(((fetchMock.mock.calls[0][1] as RequestInit).body as FormData).get("confirm_report")).toBeNull();

      await expect(API.importProject(file, "prompt", { confirmReport: true })).rejects.toBeTruthy();
      expect(((fetchMock.mock.calls[1][1] as RequestInit).body as FormData).get("confirm_report")).toBe("true");
    });

    it("reuses unauthorized handling for import requests", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        mockResponse({
          ok: false,
          status: 401,
          statusText: "Unauthorized",
        }),
      );
      vi.stubGlobal("fetch", fetchMock);
      const clearTokenMock = vi.spyOn(await import("@/utils/auth"), "clearToken");
      const location = { href: "/app/projects" };
      vi.stubGlobal("location", location);

      await expect(
        API.importProject(new File(["zip"], "demo.zip", { type: "application/zip" }))
      ).rejects.toThrow("认证已过期，请重新登录");

      expect(clearTokenMock).toHaveBeenCalledTimes(1);
      expect(location.href).toBe("/login");
    });

    describe("downloadDiagnostics", () => {
      it("parses filename from Content-Disposition and returns blob", async () => {
        const blob = new Blob(["zip-bytes"], { type: "application/zip" });
        const fetchMock = vi.fn().mockResolvedValue(
          mockResponse({
            blobData: blob,
            headers: {
              "Content-Disposition": 'attachment; filename="arcreel-diagnostics-2026-05-19-0700Z.zip"',
            },
          }),
        );
        vi.stubGlobal("fetch", fetchMock);

        const result = await API.downloadDiagnostics();

        expect(result.filename).toBe("arcreel-diagnostics-2026-05-19-0700Z.zip");
        expect(result.blob).toBe(blob);
        expect(fetchMock).toHaveBeenCalledWith(
          "/api/v1/system/logs/download",
          expect.objectContaining({ method: "GET" }),
        );
      });

      it("falls back to default filename when Content-Disposition is missing", async () => {
        const fetchMock = vi.fn().mockResolvedValue(
          mockResponse({ blobData: new Blob() }),
        );
        vi.stubGlobal("fetch", fetchMock);

        const result = await API.downloadDiagnostics();
        expect(result.filename).toBe("arcreel-diagnostics.zip");
      });

      it("triggers unauthorized handling on 401", async () => {
        const fetchMock = vi.fn().mockResolvedValue(
          mockResponse({ ok: false, status: 401, statusText: "Unauthorized" }),
        );
        vi.stubGlobal("fetch", fetchMock);
        const clearTokenMock = vi.spyOn(await import("@/utils/auth"), "clearToken");
        const location = { href: "", pathname: "/app/settings", search: "", hash: "" };
        vi.stubGlobal("location", location);

        await expect(API.downloadDiagnostics()).rejects.toThrow("认证已过期，请重新登录");
        expect(clearTokenMock).toHaveBeenCalledTimes(1);
        expect(location.href).toBe("/login?from=%2Fapp%2Fsettings");
      });

      it("throws on other HTTP errors", async () => {
        const fetchMock = vi.fn().mockResolvedValue(
          mockResponse({ ok: false, status: 500, statusText: "Internal Server Error", textData: "boom" }),
        );
        vi.stubGlobal("fetch", fetchMock);

        await expect(API.downloadDiagnostics()).rejects.toThrow();
      });
    });

  });

  describe("event streams", () => {
    afterEach(() => {
      clearToken();
      vi.useRealTimers();
    });

    it("openProjectEventStream subscribes with the bearer token in a header and dispatches named events", async () => {
      setToken("jwt-1");
      const fake = stubSseFetch();
      const onSnapshot = vi.fn();
      const onChanges = vi.fn();
      const onProjectDeleted = vi.fn();
      const onTaskProgress = vi.fn();
      const progress = { task_id: "id", phase: "waiting", seq: 1, model: "m" };

      const handle = API.openProjectEventStream({ projectName: "my project", onSnapshot, onChanges, onTaskProgress, onProjectDeleted });
      await flushStream();

      expect(fake.latest.url).toBe("/api/v1/projects/my%20project/events/stream");
      expect(fake.latest.url).not.toContain("token=");
      expect(fake.latest.headers.get("Authorization")).toBe("Bearer jwt-1");
      expect(fake.latest.headers.get("Accept")).toBe("text/event-stream");

      fake.latest.emit("snapshot", { fingerprint: "f1" });
      fake.latest.emit("changes", { fingerprint: "f2", changes: [] });
      fake.latest.emit("task_progress", progress);
      fake.latest.emit("project_deleted", { project_name: "my project" });
      fake.latest.write("event: changes\ndata: not json\n\n");
      await flushStream();

      expect(onSnapshot).toHaveBeenCalledWith({ fingerprint: "f1" });
      expect(onChanges).toHaveBeenCalledTimes(1);
      expect(onChanges).toHaveBeenCalledWith({ fingerprint: "f2", changes: [] });
      expect(onTaskProgress).toHaveBeenCalledWith(progress);
      expect(onProjectDeleted).toHaveBeenCalledWith({ project_name: "my project" });
      handle.close();
    });

    it("openProjectEventStream rebuilds the connection after the stream drops and receives a fresh snapshot", async () => {
      vi.useFakeTimers();
      const fake = stubSseFetch();
      const onSnapshot = vi.fn();
      const handle = API.openProjectEventStream({ projectName: "demo", onSnapshot });
      await flushStream();
      fake.latest.emit("snapshot", { fingerprint: "f1" });
      fake.latest.end();
      await flushStream();

      await vi.advanceTimersByTimeAsync(1000);
      await flushStream();
      expect(fake.connections).toHaveLength(2);
      fake.latest.emit("snapshot", { fingerprint: "f2" });
      await flushStream();

      expect(onSnapshot.mock.calls.map(([payload]) => payload.fingerprint)).toEqual(["f1", "f2"]);
      handle.close();
    });

    it("openAssistantEntriesStream resumes with Last-Event-ID after a drop and stops on 401", async () => {
      vi.useFakeTimers();
      setToken("jwt-1");
      const fake = stubSseFetch((index) => (index < 2 ? 200 : 401));
      const onEvent = vi.fn();
      const onError = vi.fn();

      const onOpen = vi.fn();
      const handle = API.openAssistantEntriesStream({
        onOpen,
        projectName: "demo",
        sessionId: "session-1",
        after: 4,
        onEvent,
        onError,
      });
      await flushStream();

      expect(fake.latest.url).toBe("/api/v1/projects/demo/assistant/sessions/session-1/entries/stream?after=4");
      expect(fake.latest.headers.get("Authorization")).toBe("Bearer jwt-1");
      expect(fake.latest.headers.has("Last-Event-ID")).toBe(false);

      fake.latest.emit("entry", { seq: 5, type: "user" }, "5");
      fake.latest.emit("status", { status: "running" });
      await flushStream();
      fake.latest.fail();
      await flushStream();

      expect(onEvent.mock.calls).toEqual([
        ["entry", { seq: 5, type: "user" }],
        ["status", { status: "running" }],
      ]);

      await vi.advanceTimersByTimeAsync(1000);
      await flushStream();
      expect(fake.connections).toHaveLength(2);
      expect(fake.latest.headers.get("Last-Event-ID")).toBe("5");
      expect(onOpen).toHaveBeenCalledTimes(2);

      fake.latest.end();
      await flushStream();
      await vi.advanceTimersByTimeAsync(2000);
      await flushStream();
      expect(fake.connections).toHaveLength(3);
      expect(handle.closed).toBe(true);
      expect(onError).toHaveBeenLastCalledWith(expect.objectContaining({ status: 401, retryable: false }));
      expect(localStorage.getItem("arcreel_auth_token")).toBeNull();
      await vi.advanceTimersByTimeAsync(60_000);
      expect(fake.connections).toHaveLength(3);
    });
  });

  describe("addAssetFromProject", () => {
    it("shows an asset occupancy conflict in the interface language", async () => {
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(mockResponse({
        ok: false,
        status: 409,
        jsonData: { code: "asset_resource_busy", detail: "server fallback" },
      })));
      await expect(API.addAssetFromProject({
        project_name: "demo", resource_type: "character", resource_id: "王",
      })).rejects.toMatchObject({ status: 409, message: i18n.t("errors:asset_resource_busy") });
    });
  });
});
describe("uploadFile (source) onConflict", () => {
  beforeEach(() => {
    globalThis.fetch = vi.fn();
  });

  it("passes on_conflict query when provided", async () => {
    (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mockResolvedValueOnce(
      new Response(JSON.stringify({ success: true, path: "source/a.txt", url: "/x" }), { status: 200 })
    );
    await API.uploadFile("p", "source", new File(["x"], "a.txt"), null, { onConflict: "replace" });
    const url = (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls[0]![0] as string;
    expect(url).toContain("on_conflict=replace");
  });

  it("throws ConflictError on 409 with structured detail", async () => {
    (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          detail: { existing: "a.txt", suggested_name: "a_1", message: "conflict" },
        }),
        { status: 409 }
      )
    );
    await expect(
      API.uploadFile("p", "source", new File(["x"], "a.txt"))
    ).rejects.toBeInstanceOf(ConflictError);
  });

  it("ConflictError carries existing and suggestedName", async () => {
    (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          detail: { existing: "a.txt", suggested_name: "a_1", message: "conflict" },
        }),
        { status: 409 }
      )
    );
    const call = API.uploadFile("p", "source", new File(["x"], "a.txt"));
    await expect(call).rejects.toBeInstanceOf(ConflictError);
    await expect(call).rejects.toMatchObject({ existing: "a.txt", suggestedName: "a_1" });
  });

  it("throws generic Error (not ConflictError) on 409 with malformed detail", async () => {
    (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: {} }), { status: 409 }),
    );
    const call = API.uploadFile("p", "source", new File(["x"], "a.txt"));
    await expect(call).rejects.not.toBeInstanceOf(ConflictError);
    await expect(call).rejects.toThrow("a.txt");
  });
});

describe("custom endpoint test multipart", () => {
  it("fetches the artifact with the current auth header", async () => {
    const blob = new Blob(["video"], { type: "video/mp4" });
    const fetchMock = vi.fn().mockResolvedValue(mockResponse({ blobData: blob }));
    vi.stubGlobal("fetch", fetchMock);
    setToken("session token");
    try {
      await expect(API.getTrialRunArtifact("run/1")).resolves.toBe(blob);
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/v1/custom-endpoints/trial-runs/run%2F1/artifact",
        expect.objectContaining({ headers: expect.any(Headers) }),
      );
      const headers = fetchMock.mock.calls[0][1].headers as Headers;
      expect(headers.get("Authorization")).toBe("Bearer session token");
    } finally {
      clearToken();
    }
  });

  it("uses the server asset field names and leaves the multipart boundary to the browser", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      mockResponse({ jsonData: { id: "run-1", status: "running" } }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const start = new File(["start"], "start.png", { type: "image/png" });
    const end = new File(["end"], "end.png", { type: "image/png" });
    const ref1 = new File(["ref1"], "ref1.png", { type: "image/png" });
    const ref2 = new File(["ref2"], "ref2.png", { type: "image/png" });
    const audio = new File(["audio"], "voice.wav", { type: "audio/wav" });
    const payload = { definition: {}, parameters: { model: "demo" } };

    await API.createTrialRun(payload, {
      start_image: [start],
      end_image: [end],
      reference_images: [ref1, ref2],
      reference_audio_files: [audio],
    });

    const options = fetchMock.mock.calls[0][1] as RequestInit;
    const form = options.body as FormData;
    expect(JSON.parse(String(form.get("payload")))).toEqual(payload);
    expect(form.getAll("start_image")).toEqual([start]);
    expect(form.getAll("end_image")).toEqual([end]);
    expect(form.getAll("reference_images")).toEqual([ref1, ref2]);
    expect(form.getAll("reference_audio_files")).toEqual([audio]);
    expect((options.headers as Headers).has("Content-Type")).toBe(false);
  });
});
describe("character derivative endpoints", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  function stubFetch() {
    const fetchMock = vi.fn().mockResolvedValue(mockResponse({ jsonData: { success: true } }));
    vi.stubGlobal("fetch", fetchMock);
    return fetchMock;
  }

  it("routes the compound derivative id to the two-segment versions endpoints", async () => {
    const fetchMock = stubFetch();

    await API.getVersions("demo", "character_derivatives", "阿岚/战斗装");
    await API.restoreVersion("demo", "character_derivatives", "阿岚/战斗装", 2);

    expect(fetchMock.mock.calls[0][0]).toBe(
      "/api/v1/projects/demo/versions/character-derivative/%E9%98%BF%E5%B2%9A/%E6%88%98%E6%96%97%E8%A3%85",
    );
    expect(fetchMock.mock.calls[1][0]).toBe(
      "/api/v1/projects/demo/versions/character-derivative/%E9%98%BF%E5%B2%9A/%E6%88%98%E6%96%97%E8%A3%85/restore/2",
    );
  });

  it("keeps flat resource types on the generic versions route", async () => {
    const fetchMock = stubFetch();

    await API.getVersions("demo", "characters", "阿岚");

    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/projects/demo/versions/characters/%E9%98%BF%E5%B2%9A");
  });

  it("submits a derivative generation without a prompt body", async () => {
    const fetchMock = stubFetch();

    await API.generateCharacterDerivative("demo", "阿岚", "战斗装");

    expect(fetchMock.mock.calls[0][0]).toBe(
      "/api/v1/projects/demo/generate/character/%E9%98%BF%E5%B2%9A/derivatives/%E6%88%98%E6%96%97%E8%A3%85",
    );
    expect(fetchMock.mock.calls[0][1]).toMatchObject({ method: "POST" });
    expect(fetchMock.mock.calls[0][1].body).toBeUndefined();
  });

  it("rejects non-ok memory file reads instead of returning error JSON as document content", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        mockResponse({ ok: false, status: 404, jsonData: { detail: "memory file not found" } }),
      ),
    );

    await expect(API.getAgentMemoryFile({ level: "project", projectName: "demo" }, "missing.md")).rejects.toThrow(
      "memory file not found",
    );
  });
});
