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
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    useProjectsStore.setState({ currentScripts: {} });
  });

  it("登录状态必须是布尔值，字符串不能被当成已开启登录", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(mockResponse({ jsonData: { enabled: "false" } })));
    await expect(API.getAuthStatus()).rejects.toThrow(/auth\/status/);
  });

  describe("uploads", () => {
    const file = new File(["clip"], "clip.mp4", { type: "video/mp4" });

    function upload(status: number, response: unknown, progress = vi.fn()) {
      vi.spyOn(XMLHttpRequest.prototype, "send").mockImplementation(function (this: XMLHttpRequest) {
        Object.defineProperties(this, {
          status: { value: status }, statusText: { value: "" }, response: { value: response },
        });
        this.upload.dispatchEvent(new ProgressEvent("progress", { lengthComputable: true, loaded: 1, total: 4 }));
        this.dispatchEvent(new Event("load"));
      });
      return API.uploadAssistantMedia("demo", null, file, new AbortController().signal, progress);
    }

    it("preserves progress and redirects expired media uploads back through login", async () => {
      const location = { href: "", pathname: "/app/studio", search: "", hash: "" };
      vi.stubGlobal("location", location);
      setToken("expired");
      const progress = vi.fn();
      await expect(upload(401, null, progress)).rejects.toThrow(i18n.t("errors:session_expired"));
      expect(progress).toHaveBeenCalledWith(25);
      expect(location.href).toBe("/login?from=%2Fapp%2Fstudio");
      expect(localStorage.getItem("arcreel_auth_token")).toBeNull();
    });

    it.each(["media", "asset"])("retains validation details and non-JSON status for %s", async kind => {
      const detail = [{ msg: "Invalid format" }, { msg: "Missing name" }];
      const body = { detail, code: "bad_file", diagnostic: { field: "file" } };
      vi.stubGlobal("fetch", vi.fn()
        .mockResolvedValueOnce(Response.json(body, { status: 422 }))
        .mockResolvedValueOnce(new Response("<html/>", { status: 413 })));
      const validation = kind === "media" ? upload(422, body) : API.createAsset({ type: "scene", name: "test" });
      await expect(validation).rejects.toMatchObject({
        name: "ApiRequestError", status: 422, message: "Invalid format; Missing name", ...body,
      });
      const tooLarge = kind === "media" ? upload(413, null) : API.replaceAssetImage("a1", file);
      await expect(tooLarge).rejects.toMatchObject({ name: "ApiRequestError", status: 413, message: expect.stringContaining("413") });
    });
  });

  describe("request & error envelopes", () => {
    it("returns parsed JSON and applies default JSON header", async () => {
      const fetchMock = vi.fn().mockResolvedValue(mockResponse({ jsonData: { ok: true } }));
      vi.stubGlobal("fetch", fetchMock);

      const result = await API.request("/projects");

      expect(result).toEqual({ ok: true });
      expect(fetchMock).toHaveBeenCalledWith("/api/v1/projects", expect.objectContaining({
        headers: expect.any(Headers),
      }));
      expect((fetchMock.mock.calls[0][1].headers as Headers).get("Content-Type")).toBe("application/json");
    });

    it("surfaces ApiRequestError summary + optional diagnostic, structured envelope, or statusText fallback", async () => {
      const fetchMock = vi
        .fn()
        .mockResolvedValueOnce(
          mockResponse({
            ok: false,
            jsonData: { detail: "脚本结构校验失败，请检查后重试", diagnostic: "scenes[0].shots must be a list" },
            statusText: "Unprocessable Content",
          }),
        )
        .mockResolvedValueOnce(
          mockResponse({ ok: false, jsonData: { detail: "项目不存在" }, statusText: "Not Found" }),
        )
        .mockResolvedValueOnce(
          mockResponse({
            ok: false,
            jsonData: { detail: { code: "ref_batch_empty_selection", message: "批量生成需要至少选择一个视频单元" } },
            statusText: "Service Unavailable",
          }),
        )
        .mockResolvedValueOnce(
          mockResponse({ ok: false, statusText: "Service Unavailable", jsonError: new Error("not json") }),
        );
      vi.stubGlobal("fetch", fetchMock);

      const withDiag = await API.request("/projects/demo/shots/E1S01").catch((e: unknown) => e);
      expect(withDiag).toBeInstanceOf(ApiRequestError);
      expect((withDiag as ApiRequestError).message).toBe("脚本结构校验失败，请检查后重试");
      expect((withDiag as ApiRequestError).diagnostic).toBe("scenes[0].shots must be a list");

      const withoutDiag = await API.request("/projects/missing").catch((e: unknown) => e);
      expect((withoutDiag as ApiRequestError).message).toBe("项目不存在");
      expect((withoutDiag as ApiRequestError).diagnostic).toBeUndefined();

      await expect(API.request("/projects")).rejects.toThrow("批量生成需要至少选择一个视频单元");
      await expect(API.request("/projects")).rejects.toThrow("Service Unavailable");
    });

    it("preserves a structured Agent startup failure observation", async () => {
      const failure = {
        version: 1,
        phase: "startup" as const,
        timestamp: "2026-07-23T01:02:03Z",
        project_name: "demo",
        session_id: null,
        summary: { source: "local_exception", type: "NotImplementedError", message: null },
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
          jsonData: { detail: { code: "agent_startup_failed", message: "Agent 启动失败", failure } },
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
        problems: [
          {
            code: "needs_replan" as const,
            unit_id: "E1U2",
            locations: [{ path: ["needs_replan"], line: null }],
            reason: "unit_marked_needs_replan",
            action: "replan_unit",
          },
          {
            code: "mixed_speech" as const,
            unit_id: "E1U2",
            locations: [
              { path: ["text"], line: 0 },
              { path: ["voiceover"], line: null },
            ],
            reason: "character_and_narrator_mixed",
            action: "replan_unit",
          },
        ],
      };
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(
        mockResponse({ ok: false, status: 409, jsonData: { detail: admission } }),
      ));

      const error: SpeechAdmissionError = await API.submitGeneration("demo", { action: "video", episode_id: 1, scope: "single", unit_ids: ["E1U2"] }).catch((e) => e);
      expect(error).toBeInstanceOf(SpeechAdmissionError);
      expect(error.admission).toEqual(admission);
      expect(error.message).toContain("视频单元 2 在 text:1, voiceover 同时包含角色台词和旁白");
      expect(error.message).not.toContain("U2");
    });

    it("preserves ScriptEditCommandError and ReferenceProjectionError envelopes", async () => {
      const editResult = {
        success: false,
        script: "episode_1.json",
        episode: 1,
        before_revision: 1,
        revision: 1,
        affected_ids: [],
        problems: [{
          code: "mixed_speech",
          operation_index: 2,
          unit_id: "E1S01",
          locations: [{ path: ["video_prompt"], line: 0 }],
          reason: "character_and_narrator_mixed",
          action: "replan_unit",
        }],
      };
      const projection = {
        allowed: false as const,
        kind: "reference_request_projection" as const,
        unit_id: "E1U1",
        problems: [{
          code: "video_reference_images_exceeded",
          blocking: true,
          unit_id: "E1U1",
          locations: [{ path: ["references"], line: null }],
          params: { count: 4, limit: 3, names: "张三", model: "m" },
          action: "review_reference_selection",
          message: "请减少参考图",
        }],
      };
      vi.stubGlobal(
        "fetch",
        vi.fn()
          .mockResolvedValueOnce(mockResponse({ ok: false, status: 409, jsonData: { detail: editResult } }))
          .mockResolvedValueOnce(mockResponse({ ok: false, status: 400, jsonData: { detail: projection } })),
      );

      const editErr: ScriptEditCommandError = await API.editScriptBatch("demo", { episode: 1, expected_revision: 1, operations: [] }).catch((e) => e);
      expect(editErr).toBeInstanceOf(ScriptEditCommandError);
      expect(editErr.result).toEqual(editResult);

      const projCall = API.submitGeneration("demo", { action: "video", episode_id: 1, scope: "single", unit_ids: ["E1U1"] });
      await expect(projCall).rejects.toBeInstanceOf(ReferenceProjectionError);
      await expect(projCall).rejects.toMatchObject({ message: "请减少参考图", projection });
    });

    it.each([
      ["/app", "/login"],
      ["/app/projects/demo", "/login?from=%2Fapp%2Fprojects%2Fdemo"],
    ])("clears auth and redirects on 401 from %s to %s", async (pathname, expectedHref) => {
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(mockResponse({ ok: false, status: 401, statusText: "Unauthorized" })));
      const clearTokenMock = vi.spyOn(await import("@/utils/auth"), "clearToken");
      const location = { href: "", pathname, search: "", hash: "" };
      vi.stubGlobal("location", location);

      await expect(API.request("/projects")).rejects.toThrow("认证已过期，请重新登录");

      expect(clearTokenMock).toHaveBeenCalledTimes(1);
      expect(location.href).toBe(expectedHref);
    });

    it("preserves JSON and proxy errors and uses localized messages when detail is absent", async () => {
      await i18n.changeLanguage("en");
      try {
        const file = new File(["x"], "a.txt");
        const failures = [
          { body: "{}", statusText: "", requestMessage: "Request failed", uploadMessage: "Upload failed" },
          {
            body: "<html>Gateway Timeout</html>",
            statusText: "",
            requestMessage: "Request failed (504)",
            uploadMessage: "Upload failed (504)",
          },
          { body: "Bad gateway", statusText: "Gateway Timeout", requestMessage: "Gateway Timeout", uploadMessage: "Gateway Timeout" },
          {
            body: JSON.stringify({ detail: "Account unavailable" }),
            statusText: "",
            requestMessage: "Account unavailable",
            uploadMessage: "Account unavailable",
          },
        ];
        for (const { body, statusText, requestMessage, uploadMessage } of failures) {
          vi.stubGlobal("fetch", async () => new Response(body, { status: 504, statusText }));
          await expect(API.request("/projects")).rejects.toMatchObject({ status: 504, message: requestMessage });
          await expect(API.uploadFile("demo", "source", file)).rejects.toMatchObject({ status: 504, message: uploadMessage });
        }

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
  });

  describe("non-trivial URL, query, and payload contracts", () => {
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
        url, method: init?.method, body: typeof init?.body === "string" ? JSON.parse(init.body) : undefined,
      }));
      expect(requests).toEqual([
        { url: root, method: "PUT", body: create },
        { url: root, method: "PUT", body: save },
        { url: `${root}?delete_remote_objects=false&expected_connection_id=17&reset_new_image_target=true`, method: "DELETE", body: undefined },
        { url: `${root}/relocation/cancel`, method: "POST", body: { expected_connection_id: 17 } },
        { url: `${root}/relocation/run`, method: "POST", body: run },
        {
          url: `${root}/relocation/force-disconnect`,
          method: "POST",
          body: { confirm: true, expected_connection_id: 17, acknowledged_unrecoverable_keys: ["holder:item:path:digest"] },
        },
      ]);
    });

    it("encodes video capabilities constraints and never sends an episode parameter", async () => {
      const requestSpy = vi.spyOn(API, "request").mockResolvedValue({} as never);

      await API.getVideoCapabilities("a b");
      await API.getVideoCapabilities("demo", { videoBackend: "gemini/veo-3", resolution: "1080p", usesReferenceImages: true });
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
    });

    it("limits record-specific filters to usage records and preserves shared session filters", async () => {
      const request = vi.spyOn(apiTransport, "request").mockResolvedValue({} as never);
      const { signal } = new AbortController();
      const query = {
        projectName: "", scopeKind: "global", providers: ["a", "b"], models: ["a/m"],
        mediaTypes: ["video"], statuses: ["failed"], segmentIds: ["1", "2"],
        since: "2026-01-01", until: "2026-02-01", limit: 0, cursor: "s+", view: "generation",
      } as const;
      await API.getUsageRecords(query, { signal });
      await API.getUsageSessions(query, { signal });
      expect(request.mock.calls).toEqual([
        ["/usage/records?project_name=&scope_kind=global&provider=a%2Cb&model=a%2Fm&media_type=video&status=failed&segment_id=1%2C2&since=2026-01-01&until=2026-02-01&limit=0&cursor=s%2B&view=generation", { signal }],
        ["/usage/sessions?project_name=&provider=a%2Cb&model=a%2Fm&since=2026-01-01&until=2026-02-01&limit=0&cursor=s%2B", { signal }],
      ]);
    });

    it("encodes workspace filters, asset/script queries, task filters, and forwards AbortSignal", async () => {
      const requestSpy = vi.spyOn(apiTransport, "request").mockResolvedValue({ task: { task_id: "t1", status: "failed" } } as never);
      const { signal } = new AbortController();

      await API.getWorkspace("a b", { episodes: [3, 1, 3], signal });
      await API.getWorkspace("a b", { includeEpisodes: false });
      await API.previewProjectAssetDeletion("demo", "character", "Hero");
      await API.renameProjectAsset("demo", "product", "Phone", "Tablet", { dryRun: true });
      await API.editImage("a b", { resourceType: "scene_derivative", resourceId: "Room/Night", instruction: "rain" });
      await API.editImage("a b", { resourceType: "character", resourceId: "Hero", instruction: "red hair" });
      await API.editImage("a b", { resourceType: "storyboard", resourceId: "E1S01", instruction: "clean", scriptFile: "episode_1.json" });
      await API.refreshMarketSources({ staleOnly: true, signal });
      await API.listTasks({ projectName: "demo", status: "running", taskType: "video", source: "webui", page: 2, pageSize: 10 }, { signal });
      const unwrapped = await API.getTask("task id", { signal });

      expect(unwrapped).toMatchObject({ task_id: "t1", status: "failed" });
      expect(requestSpy.mock.calls).toEqual([
        ["/projects/a%20b/workspace?episodes=1&episodes=3", { signal }],
        ["/projects/a%20b/workspace?include_episodes=false", { signal: undefined }],
        ["/projects/demo/characters/Hero?dry_run=true", { method: "DELETE", signal: undefined }],
        ["/projects/demo/products/Phone/rename", { method: "POST", body: JSON.stringify({ new_name: "Tablet", dry_run: true }), signal: undefined }],
        ["/projects/a%20b/edit/image", { method: "POST", body: JSON.stringify({ resource_type: "scene_derivative", resource_id: "Room/Night", instruction: "rain", script_file: null }) }],
        ["/projects/a%20b/edit/image", { method: "POST", body: JSON.stringify({ resource_type: "character", resource_id: "Hero", instruction: "red hair", script_file: null }) }],
        ["/projects/a%20b/edit/image", { method: "POST", body: JSON.stringify({ resource_type: "storyboard", resource_id: "E1S01", instruction: "clean", script_file: "episode_1.json" }) }],
        ["/market/refresh?stale_only=true", { method: "POST", signal }],
        ["/tasks?project_name=demo&status=running&task_type=video&source=webui&page=2&page_size=10", { signal }],
        ["/tasks/task%20id", { signal }],
      ]);
    });

    it("rejects unsupported content_mode updates before sending the request, while allowing aspect_ratio", async () => {
      const requestSpy = vi.spyOn(apiTransport, "request").mockResolvedValue({ success: true } as never);

      await expect(API.updateProject("demo", { content_mode: "drama" } as never)).rejects.toThrow("项目创建后不支持修改 content_mode");
      expect(requestSpy).not.toHaveBeenCalled();

      await API.updateProject("demo", { aspect_ratio: "16:9" });
      expect(requestSpy).toHaveBeenCalledExactlyOnceWith("/projects/demo", {
        method: "PATCH",
        body: JSON.stringify({ aspect_ratio: "16:9" }),
      });
    });

    it.each([
      [undefined, "/api/v1/projects/demo%20project/characters/Hero%20One/prompt-preview"],
      ["Silver Cape", "/api/v1/projects/demo%20project/characters/Hero%20One/derivatives/Silver%20Cape/prompt-preview"],
    ])("posts asset prompt preview to the encoded path (%s)", async (derivativeName, expectedUrl) => {
      const body = { text: "最终文本", unavailable: null, warnings: [] };
      const fetchMock = vi.fn().mockResolvedValue(mockResponse({ jsonData: body }));
      vi.stubGlobal("fetch", fetchMock);
      const { signal } = new AbortController();

      const result = await API.previewAssetPrompt("demo project", "character", "Hero One", "草稿", { signal, derivativeName });

      expect(result).toEqual(body);
      expect(fetchMock).toHaveBeenCalledWith(expectedUrl, expect.objectContaining({
        method: "POST", body: JSON.stringify({ description: "草稿" }), signal,
      }));
    });

    it("keeps the scene and variant as independently encoded REST segments", async () => {
      const fetchMock = vi.fn().mockResolvedValue(mockResponse({ jsonData: { success: true } }));
      vi.stubGlobal("fetch", fetchMock);
      const path = "/api/v1/projects/demo/scenes/Living%20Room/derivatives";
      const variant = path + "/Night%20%231";
      const versions = "/api/v1/projects/demo/versions/scene-derivative/Living%20Room/Night%20%231";
      const args = ["demo", "scene", "Living Room", "Night #1"] as const;
      await API.addAssetDerivative(...args, "Moonlight");
      await API.updateAssetDerivative(...args, { image_model: null });
      await API.renameAssetDerivative(...args, "Night #2");
      await API.uploadAssetDerivativeSheet(...args, new File(["image"], "variant.png"));
      await API.previewAssetPrompt("demo", "scene", "Living Room", "Moonlight", { derivativeName: "Night #1" });
      await API.getVersions("demo", "scene_derivatives", "Living Room/Night #1");
      await API.restoreVersion("demo", "scene_derivatives", "Living Room/Night #1", 3);
      await API.deleteAssetDerivative(...args);
      expect(fetchMock.mock.calls.map(([url, init]) => [url, init.method ?? "GET"])).toEqual([
        [path, "POST"], [variant, "PATCH"], [variant + "/rename", "POST"], [variant + "/upload", "POST"],
        [variant + "/prompt-preview", "POST"], [versions, "GET"], [versions + "/restore/3", "POST"], [variant, "DELETE"],
      ]);
      expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toEqual({ image_model: null });
    });

    it("routes character_derivatives to two-segment versions endpoints while keeping flat types generic", async () => {
      const fetchMock = vi.fn().mockResolvedValue(mockResponse({ jsonData: { success: true } }));
      vi.stubGlobal("fetch", fetchMock);

      await API.getVersions("demo", "character_derivatives", "阿岚/战斗装");
      await API.restoreVersion("demo", "character_derivatives", "阿岚/战斗装", 2);
      await API.getVersions("demo", "characters", "阿岚");

      expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
        "/api/v1/projects/demo/versions/character-derivative/%E9%98%BF%E5%B2%9A/%E6%88%98%E6%96%97%E8%A3%85",
        "/api/v1/projects/demo/versions/character-derivative/%E9%98%BF%E5%B2%9A/%E6%88%98%E6%96%97%E8%A3%85/restore/2",
        "/api/v1/projects/demo/versions/characters/%E9%98%BF%E5%B2%9A",
      ]);
    });

    it("builds static file, global asset, and stream URLs", () => {
      expect(API.getFileUrl("my project", "characters/A#1/50%?.png", "x&y", { width: 160 })).toBe(
        "/api/v1/files/my%20project/characters/A%231/50%25%3F.png?v=x%26y&w=160",
      );
      expect(API.getFileUrl("my project", "source/a.txt", null)).toBe("/api/v1/files/my%20project/source/a.txt");
      expect(API.getFileUrl("my project", "source/a.txt", "")).toBe("/api/v1/files/my%20project/source/a.txt");
      expect(API.getFileUrl("demo", "storyboards/E1S1.png", 1712345678901, { width: 320 })).toBe(
        "/api/v1/files/demo/storyboards/E1S1.png?v=1712345678901&w=320",
      );
      expect(API.getFileUrl("demo", "storyboards/E1S1.png", null, { width: 160 })).toBe(
        "/api/v1/files/demo/storyboards/E1S1.png?w=160",
      );
      expect(API.getFileUrl("demo", "storyboards/E1S1.png", 7, {})).toBe("/api/v1/files/demo/storyboards/E1S1.png?v=7");
      expect(API.getAssistantEntriesStreamUrl("demo", "session-1")).toBe("/api/v1/projects/demo/assistant/sessions/session-1/entries/stream");
      expect(API.getAssistantEntriesStreamUrl("demo", "session-1", 7)).toBe("/api/v1/projects/demo/assistant/sessions/session-1/entries/stream?after=7");
      expect(API.getGlobalAssetUrl("global_assets/character/abc.png", "123")).toBe("/api/v1/global-assets/character/abc.png?fp=123");
      expect(API.getGlobalAssetUrl(null)).toBeNull();
      expect(API.getGlobalAssetUrl("regular/path.png")).toBeNull();
    });

    it("requests and downloads the same versioned Jianying package", async () => {
      const fetchMock = vi.fn().mockResolvedValue(mockResponse({ jsonData: { download_token: "fake", expires_in: 300 } }));
      vi.stubGlobal("fetch", fetchMock);
      const file = {
        kind: "jianying_draft", version: 3, narration: "without_narration",
        draft_path: "/example/a/Drafts & more", jianying_version: "5",
      } as const;
      const grant = await API.requestRenderToken("demo", "tl-1", file);
      const base = "/api/v1/projects/demo/edit-timelines/tl-1";
      expect(fetchMock.mock.calls[0][0]).toBe(`${base}/download/token`);
      expect(fetchMock.mock.calls[0][1]).toMatchObject({ method: "POST", body: JSON.stringify(file) });
      const url = new URL(API.getRenderDownloadUrl("demo", "tl-1", file, grant.download_token), location.origin);
      expect(url.pathname).toBe(`${base}/jianying-draft/download`);
      expect(Object.fromEntries(url.searchParams)).toEqual({
        version: "3", narration: "without_narration", draft_path: "/example/a/Drafts & more",
        jianying_version: "5", download_token: "fake",
      });
    });

  });

  describe("multipart, text, blob, and import/export endpoints", () => {
    it("uploads files via multipart form with query params, handles 409 ConflictError and asset occupancy", async () => {
      const fetchMock = vi
        .fn()
        .mockResolvedValueOnce(mockResponse({ jsonData: { success: true, path: "source/a.txt", filename: "a.txt" } }))
        .mockResolvedValueOnce(
          new Response(JSON.stringify({ detail: { existing: "a.txt", suggested_name: "a_1", message: "conflict" } }), { status: 409 }),
        )
        .mockResolvedValueOnce(new Response(JSON.stringify({ detail: {} }), { status: 409 }))
        .mockResolvedValueOnce(mockResponse({ ok: false, status: 409, jsonData: { code: "asset_resource_busy", detail: "server fallback" } }))
        .mockResolvedValueOnce(mockResponse({ ok: false, status: 409, jsonData: { code: "asset_resource_busy", detail: "server fallback" } }));
      vi.stubGlobal("fetch", fetchMock);
      const file = new File(["hello"], "a.txt", { type: "text/plain" });

      await API.uploadFile("my project", "source", file, "x y", { role: "whole_source", onConflict: "rename" });
      expect(fetchMock.mock.calls[0][0]).toBe(
        "/api/v1/projects/my%20project/upload/source?name=x%20y&on_conflict=rename&role=whole_source",
      );
      const form = fetchMock.mock.calls[0][1].body;
      expect(form).toBeInstanceOf(FormData);
      expect(form.get("file")).toBe(file);

      const conflictCall = API.uploadFile("p", "source", file);
      await expect(conflictCall).rejects.toBeInstanceOf(ConflictError);
      await expect(conflictCall).rejects.toMatchObject({ existing: "a.txt", suggestedName: "a_1" });

      const malformed409 = API.uploadFile("p", "source", file);
      await expect(malformed409).rejects.not.toBeInstanceOf(ConflictError);
      await expect(malformed409).rejects.toThrow("a.txt");

      for (const uploadType of ["character", "character_audio_ref"] as const) {
        await expect(API.uploadFile("demo", uploadType, new File(["c"], "asset"), "Alice"))
          .rejects.toMatchObject({ status: 409, message: i18n.t("errors:asset_resource_busy") });
      }
    });

    it("surfaces asset_resource_busy in the interface language on addAssetFromProject", async () => {
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(mockResponse({
        ok: false,
        status: 409,
        jsonData: { code: "asset_resource_busy", detail: "server fallback" },
      })));

      await expect(API.addAssetFromProject({
        project_name: "demo", resource_type: "character", resource_id: "王",
      })).rejects.toMatchObject({ status: 409, message: i18n.t("errors:asset_resource_busy") });
    });

    it("fetches market entry icons as blobs", async () => {
      const blob = new Blob(["png"], { type: "image/png" });
      const fetchMock = vi
        .fn()
        .mockResolvedValueOnce(mockResponse({ blobData: blob }))
        .mockResolvedValueOnce(mockResponse({ ok: false, status: 502, jsonData: { detail: "无法取回" } }));
      vi.stubGlobal("fetch", fetchMock);

      await expect(API.getMarketEntryIcon(3, "kling-master", "1.0.0+b")).resolves.toBe(blob);
      expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/market/sources/3/entries/kling-master/icon?v=1.0.0%2Bb");
      await expect(API.getMarketEntryIcon(3, "kling-master", "1.0.0")).rejects.toThrow("无法取回");
    });

    it("imports project preserving validation diagnostics, 409 conflict, migration confirmation, and 401 redirect", async () => {
      const report = { schema_version: 2, adjusted: [], skipped: [] };
      const fetchMock = vi
        .fn()
        .mockResolvedValueOnce(mockResponse({
          ok: false,
          statusText: "Bad Request",
          jsonData: {
            detail: "导入包校验失败",
            errors: ["缺少 project.json"],
            warnings: ["extra"],
            diagnostics: {
              blocking: [{ code: "validation_error", message: "缺少 project.json" }],
              auto_fixable: [{ code: "missing_clues_field", message: "segments[0]: 补全缺失字段 clues_in_segment" }],
              warnings: [{ code: "validation_warning", message: "发现未识别的附加文件/目录：extra" }],
            },
          },
        }))
        .mockResolvedValueOnce(mockResponse({
          ok: false,
          status: 409,
          statusText: "Conflict",
          jsonData: { detail: "检测到项目编号冲突", errors: [], warnings: [], conflict_project_name: "demo" },
        }))
        .mockResolvedValueOnce(mockResponse({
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
          },
        }))
        .mockResolvedValueOnce(mockResponse({ jsonData: { success: true, project_name: "demo" } }))
        .mockResolvedValueOnce(mockResponse({ ok: false, status: 401, statusText: "Unauthorized" }));
      vi.stubGlobal("fetch", fetchMock);
      const file = new File(["zip"], "demo.zip", { type: "application/zip" });

      await expect(API.importProject(file)).rejects.toMatchObject({
        message: "导入包校验失败",
        errors: ["缺少 project.json"],
        warnings: ["extra"],
        diagnostics: {
          blocking: [{ code: "validation_error", message: "缺少 project.json" }],
          auto_fixable: [{ code: "missing_clues_field", message: "segments[0]: 补全缺失字段 clues_in_segment" }],
          warnings: [{ code: "validation_warning", message: "发现未识别的附加文件/目录：extra" }],
        },
      });
      await expect(API.importProject(file)).rejects.toMatchObject({ status: 409, conflict_project_name: "demo" });
      await expect(API.importProject(file)).rejects.toMatchObject({
        status: 409,
        confirmation_required: true,
        migration_report: report,
        migration_report_episodes: [{ episode: 1, title: "雨夜" }],
      });
      expect(((fetchMock.mock.calls[2][1] as RequestInit).body as FormData).get("confirm_report")).toBeNull();

      await expect(API.importProject(file, "prompt", { confirmReport: true })).resolves.toMatchObject({ project_name: "demo" });
      expect(((fetchMock.mock.calls[3][1] as RequestInit).body as FormData).get("confirm_report")).toBe("true");

      const clearTokenMock = vi.spyOn(await import("@/utils/auth"), "clearToken");
      const location = { href: "/app/projects" };
      vi.stubGlobal("location", location);
      await expect(API.importProject(file)).rejects.toThrow("认证已过期，请重新登录");
      expect(clearTokenMock).toHaveBeenCalledTimes(1);
      expect(location.href).toBe("/login");
    });

    it("downloads diagnostics with Content-Disposition fallback, 401 redirect, and HTTP error", async () => {
      const zip = new Blob(["zip-bytes"], { type: "application/zip" });
      const fetchMock = vi
        .fn()
        .mockResolvedValueOnce(mockResponse({ blobData: zip, headers: { "Content-Disposition": 'attachment; filename="arcreel-diagnostics-2026.zip"' } }))
        .mockResolvedValueOnce(mockResponse({ blobData: zip }))
        .mockResolvedValueOnce(mockResponse({ ok: false, status: 500, statusText: "Internal Server Error", textData: "boom" }))
        .mockResolvedValueOnce(mockResponse({ ok: false, status: 401, statusText: "Unauthorized" }));
      vi.stubGlobal("fetch", fetchMock);

      expect(await API.downloadDiagnostics()).toEqual({ blob: zip, filename: "arcreel-diagnostics-2026.zip" });
      expect((await API.downloadDiagnostics()).filename).toBe("arcreel-diagnostics.zip");
      await expect(API.downloadDiagnostics()).rejects.toThrow("HTTP 500");

      const clearTokenMock = vi.spyOn(await import("@/utils/auth"), "clearToken");
      const location = { href: "", pathname: "/app/settings", search: "", hash: "" };
      vi.stubGlobal("location", location);
      await expect(API.downloadDiagnostics()).rejects.toThrow("认证已过期，请重新登录");
      expect(clearTokenMock).toHaveBeenCalledTimes(1);
      expect(location.href).toBe("/login?from=%2Fapp%2Fsettings");
    });

    it("fetches trial run artifacts with auth header and posts trial run multipart without overriding Content-Type", async () => {
      const blob = new Blob(["video"], { type: "video/mp4" });
      const fetchMock = vi
        .fn()
        .mockResolvedValueOnce(mockResponse({ blobData: blob }))
        .mockResolvedValueOnce(mockResponse({ jsonData: { id: "run-1", status: "running" } }));
      vi.stubGlobal("fetch", fetchMock);
      setToken("session token");
      try {
        await expect(API.getTrialRunArtifact("run/1")).resolves.toBe(blob);
        expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/custom-endpoints/trial-runs/run%2F1/artifact");
        expect((fetchMock.mock.calls[0][1].headers as Headers).get("Authorization")).toBe("Bearer session token");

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

        const options = fetchMock.mock.calls[1][1] as RequestInit;
        const form = options.body as FormData;
        const payloadField = form.get("payload");
        expect(typeof payloadField).toBe("string");
        expect(JSON.parse(payloadField as string)).toEqual(payload);
        expect(form.getAll("start_image")).toEqual([start]);
        expect(form.getAll("end_image")).toEqual([end]);
        expect(form.getAll("reference_images")).toEqual([ref1, ref2]);
        expect(form.getAll("reference_audio_files")).toEqual([audio]);
        expect((options.headers as Headers).has("Content-Type")).toBe(false);
      } finally {
        clearToken();
      }
    });
  });

  describe("event streams", () => {
    afterEach(() => {
      clearToken();
      vi.useRealTimers();
    });

    it("posts an Agent probe once and delivers split SSE frames before completion", async () => {
      const fake = stubSseFetch();
      const options = { signal: new AbortController().signal, onStatus: vi.fn(), onDelta: vi.fn(), onDone: vi.fn() };
      const stream = API.streamTestAgent(12, options);
      expect(fake.fetchMock).toHaveBeenCalledWith("/api/v1/agent/agents/12/test/stream",
        expect.objectContaining({ method: "POST", signal: options.signal }));
      fake.latest.emit("status", { phase: "sending" });
      fake.latest.write('event: delta\ndata: {"text":"Hel');
      fake.latest.write('lo"}\n\n');
      await flushStream();
      expect(options.onStatus).toHaveBeenCalledWith("sending");
      expect(options.onDelta).toHaveBeenCalledWith("Hello");
      expect(options.onDone).not.toHaveBeenCalled();
      const done = { overall: "ok", reply: "Hello", latency_ms: 47, diagnosis: null, error: null };
      fake.latest.emit("done", done);
      await stream;
      expect(fake.latest.response.body?.locked).toBe(false);
      expect(() => fake.latest.write("late data")).toThrow(/closed|cannot enqueue/i);
      expect(options.onDone).toHaveBeenCalledWith(done);
      const dropped = API.streamTestAgent(12, options);
      fake.latest.end();
      await expect(dropped).rejects.toThrow("事件流已结束");
      expect(fake.connections).toHaveLength(2);
    });

    it("openProjectEventStream subscribes with bearer header, dispatches named events, and ignores malformed JSON", async () => {
      setToken("jwt-1");
      const fake = stubSseFetch();
      const onSnapshot = vi.fn();
      const onChanges = vi.fn();
      const onProjectDeleted = vi.fn();
      const onAssistantSessionActivity = vi.fn();

      const handle = API.openProjectEventStream({ projectName: "my project", onSnapshot, onChanges, onProjectDeleted, onAssistantSessionActivity });
      await flushStream();

      expect(fake.latest.url).toBe("/api/v1/projects/my%20project/events/stream");
      expect(fake.latest.headers.get("Authorization")).toBe("Bearer jwt-1");
      expect(fake.latest.headers.get("Accept")).toBe("text/event-stream");

      fake.latest.emit("snapshot", { fingerprint: "f1" });
      fake.latest.emit("changes", { fingerprint: "f2", changes: [] });
      const activity = { project_name: "my project", session_id: "s", status: "running", attention: "approval", resumed: false };
      for (const patch of [{ status: "other" }, { attention: true }, { resumed: "false" }, { session_id: "" }, { project_name: "other" }, {}]) {
        fake.latest.emit("assistant_session_activity", { ...activity, ...patch });
        await flushStream();
      }
      fake.latest.emit("project_deleted", { project_name: "my project" });
      fake.latest.write("event: changes\ndata: not json\n\n");
      await flushStream();

      expect(onSnapshot).toHaveBeenCalledWith({ fingerprint: "f1" });
      expect(onChanges).toHaveBeenCalledTimes(1);
      expect(onChanges).toHaveBeenCalledWith({ fingerprint: "f2", changes: [] });
      expect(onAssistantSessionActivity).toHaveBeenCalledTimes(1);
      expect(onAssistantSessionActivity).toHaveBeenCalledWith(activity);
      expect(onProjectDeleted).toHaveBeenCalledWith({ project_name: "my project" });
      handle.close();
    });

    it("openProjectEventStream rebuilds the connection after drop and receives a fresh snapshot", async () => {
      vi.useFakeTimers();
      const fake = stubSseFetch();
      const onSnapshot = vi.fn();
      const handle = API.openProjectEventStream({ projectName: "demo", onSnapshot });
      await flushStream();
      fake.latest.emit("snapshot", { fingerprint: "f1" });
      fake.latest.end();
      await flushStream();

      await vi.advanceTimersByTimeAsync(1250);
      await flushStream();
      expect(fake.connections).toHaveLength(2);
      fake.latest.emit("snapshot", { fingerprint: "f2" });
      await flushStream();

      expect(onSnapshot.mock.calls.map(([payload]) => payload.fingerprint)).toEqual(["f1", "f2"]);
      handle.close();
    });

    it("openProjectEventStream forwards Last-Event-ID on reconnect and dispatches resumed event", async () => {
      vi.useFakeTimers();
      const fake = stubSseFetch();
      const onSnapshot = vi.fn();
      const onResumed = vi.fn();
      const handle = API.openProjectEventStream({ projectName: "demo", onSnapshot, onResumed });
      await flushStream();
      fake.latest.write('id: epoch1:7\nevent: snapshot\ndata: {"project_name":"demo","fingerprint":"f1","generated_at":"2026-03-01T00:00:00Z"}\n\n');
      fake.latest.end();
      await flushStream();

      await vi.advanceTimersByTimeAsync(1250);
      await flushStream();
      expect(fake.connections).toHaveLength(2);
      expect(fake.latest.headers.get("Last-Event-ID")).toBe("epoch1:7");
      fake.latest.write('id: epoch1:7\nevent: resumed\ndata: {"project_name":"demo","fingerprint":"f1","replayed":0,"generated_at":"2026-03-01T00:00:01Z"}\n\n');
      await flushStream();

      expect(onSnapshot).toHaveBeenCalledTimes(1);
      expect(onResumed).toHaveBeenCalledWith({
        project_name: "demo",
        fingerprint: "f1",
        replayed: 0,
        generated_at: "2026-03-01T00:00:01Z",
      });
      handle.close();
    });

    it("openAssistantEntriesStream resumes with Last-Event-ID after a drop and stops permanently on 401", async () => {
      vi.useFakeTimers();
      setToken("jwt-1");
      const location = { href: "", pathname: "/app/studio", search: "", hash: "" };
      vi.stubGlobal("location", location);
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

      await vi.advanceTimersByTimeAsync(1250);
      await flushStream();
      expect(fake.connections).toHaveLength(2);
      expect(fake.latest.headers.get("Last-Event-ID")).toBe("5");
      expect(onOpen).toHaveBeenCalledTimes(2);

      fake.latest.end();
      await flushStream();
      await vi.advanceTimersByTimeAsync(2500);
      await flushStream();
      expect(fake.connections).toHaveLength(3);
      expect(handle.closed).toBe(true);
      expect(onError).toHaveBeenLastCalledWith(expect.objectContaining({ status: 401, retryable: false }));
      expect(location.href).toBe("/login?from=%2Fapp%2Fstudio");
      expect(localStorage.getItem("arcreel_auth_token")).toBeNull();
      await vi.advanceTimersByTimeAsync(60_000);
      expect(fake.connections).toHaveLength(3);
    });
  });
});
