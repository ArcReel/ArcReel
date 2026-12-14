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
              { path: ["utterances", 0, "text"], line: null },
              { path: ["utterances", 1, "text"], line: null },
            ],
            reason: "character_and_narrator_mixed",
            action: "replan_unit",
          },
        ],
      };
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(
        mockResponse({ ok: false, status: 409, jsonData: { detail: admission } }),
      ));

      const error: SpeechAdmissionError = await API.generateVideo("demo", "E1U2", "vid", "episode_1.json").catch((e) => e);

      expect(error).toBeInstanceOf(SpeechAdmissionError);
      expect(error.admission).toEqual(admission);
      expect(error.message).toContain("视频单元 2 在 utterances.0.text, utterances.1.text 同时包含角色台词和旁白");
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
          locations: [{ path: ["utterances", 0, "text"], line: null }],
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

      const editErr: ScriptEditCommandError = await API.updateScene("demo", 1, "E1S01", "episode_1.json", { note: "keep" }).catch((e) => e);
      expect(editErr).toBeInstanceOf(ScriptEditCommandError);
      expect(editErr.result).toEqual(editResult);

      const projCall = API.precheckReferenceVideoDuration("demo", 1, "E1U1");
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
        url, method: init?.method, body: init?.body && JSON.parse(String(init.body)),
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
      for (const path of paths) expect(path).not.toContain("episode");
    });

    it("encodes workspace filters, asset/script queries, task filters, and forwards AbortSignal", async () => {
      const requestSpy = vi.spyOn(apiTransport, "request").mockResolvedValue({ task: { task_id: "t1", status: "failed" } } as never);
      const { signal } = new AbortController();

      await API.generateVideo("demo", "seg-1", "vid", "episode_1.json");
      await API.generateVideo("demo", "seg-1", "vid", "episode_1.json", 8);
      await API.getWorkspace("a b", { episodes: [3, 1, 3], signal });
      await API.getWorkspace("a b", { includeEpisodes: false });
      await API.previewProjectAssetDeletion("demo", "character", "Hero");
      await API.renameProjectAsset("demo", "product", "Phone", "Tablet", { dryRun: true });
      await API.editImage("a b", { resourceType: "character", resourceId: "Hero", instruction: "red hair" });
      await API.editImage("a b", { resourceType: "storyboard", resourceId: "E1S01", instruction: "clean", scriptFile: "episode_1.json" });
      await API.saveScriptReviewContent("a b", 2, { segments: [] }, "fp 1");
      await API.confirmScriptReview("a b", 3);
      await API.refreshMarketSources({ staleOnly: true, signal });
      await API.listTasks({ projectName: "demo", status: "running", taskType: "video", source: "webui", page: 2, pageSize: 10 }, { signal });
      const unwrapped = await API.getTask("task id", { signal });

      expect(unwrapped).toMatchObject({ task_id: "t1", status: "failed" });
      expect(requestSpy.mock.calls).toEqual([
        ["/projects/demo/generate/video/seg-1", { method: "POST", body: JSON.stringify({ prompt: "vid", script_file: "episode_1.json", duration_seconds: 4 }) }],
        ["/projects/demo/generate/video/seg-1", { method: "POST", body: JSON.stringify({ prompt: "vid", script_file: "episode_1.json", duration_seconds: 8 }) }],
        ["/projects/a%20b/workspace?episodes=1&episodes=3", { signal }],
        ["/projects/a%20b/workspace?include_episodes=false", { signal: undefined }],
        ["/projects/demo/characters/Hero?dry_run=true", { method: "DELETE", signal: undefined }],
        ["/projects/demo/products/Phone/rename", { method: "POST", body: JSON.stringify({ new_name: "Tablet", dry_run: true }), signal: undefined }],
        ["/projects/a%20b/edit/image", { method: "POST", body: JSON.stringify({ resource_type: "character", resource_id: "Hero", instruction: "red hair", script_file: null }) }],
        ["/projects/a%20b/edit/image", { method: "POST", body: JSON.stringify({ resource_type: "storyboard", resource_id: "E1S01", instruction: "clean", script_file: "episode_1.json" }) }],
        ["/projects/a%20b/episodes/2/script-review/content?base_fingerprint=fp%201", { method: "PUT", body: JSON.stringify({ segments: [] }) }],
        ["/projects/a%20b/episodes/3/script-review/confirm", { method: "POST", body: JSON.stringify({ overwrite_revision: null }) }],
        ["/market/refresh?stale_only=true", { method: "POST", signal }],
        ["/tasks?project_name=demo&status=running&task_type=video&source=webui&page=2&page_size=10", { signal }],
        ["/tasks/task%20id", { signal }],
      ]);
    });

    it("rejects unsupported content_mode updates before sending the request, while allowing aspect_ratio", async () => {
      const requestSpy = vi.spyOn(apiTransport, "request").mockResolvedValue({ success: true } as never);

      await expect(API.updateProject("demo", { content_mode: "drama" } as never)).rejects.toThrow("项目创建后不支持修改 content_mode");
      expect(requestSpy).not.toHaveBeenCalled();

      await expect(API.updateProject("demo", { aspect_ratio: "16:9" })).resolves.not.toThrow();
      expect(requestSpy).toHaveBeenCalledOnce();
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

    it("routes character_derivatives to two-segment versions endpoints while keeping flat types generic", async () => {
      const fetchMock = vi.fn().mockResolvedValue(mockResponse({ jsonData: { success: true } }));
      vi.stubGlobal("fetch", fetchMock);

      await API.getVersions("demo", "character_derivatives", "阿岚/战斗装");
      await API.restoreVersion("demo", "character_derivatives", "阿岚/战斗装", 2);
      await API.getVersions("demo", "characters", "阿岚");
      await API.generateCharacterDerivative("demo", "阿岚", "战斗装");

      expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
        "/api/v1/projects/demo/versions/character-derivative/%E9%98%BF%E5%B2%9A/%E6%88%98%E6%96%97%E8%A3%85",
        "/api/v1/projects/demo/versions/character-derivative/%E9%98%BF%E5%B2%9A/%E6%88%98%E6%96%97%E8%A3%85/restore/2",
        "/api/v1/projects/demo/versions/characters/%E9%98%BF%E5%B2%9A",
        "/api/v1/projects/demo/generate/character/%E9%98%BF%E5%B2%9A/derivatives/%E6%88%98%E6%96%97%E8%A3%85",
      ]);
      expect(fetchMock.mock.calls[3][1]).toMatchObject({ method: "POST" });
      expect(fetchMock.mock.calls[3][1].body).toBeUndefined();
    });

    it("builds static file, global asset, and stream URLs", () => {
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

    it("serializes reference-video unit/batch admission and preview payloads, handles 204 delete, and sends no query string on precheck/cost-estimate", async () => {
      const fetchMock = vi
        .fn()
        .mockResolvedValueOnce(new Response(JSON.stringify({ task_id: "t-1", deduped: false }), { status: 202 }))
        .mockResolvedValueOnce(
          new Response(JSON.stringify({ decision: "admitted", task_ids: ["t-1"], units: [], deduped: false }), { status: 200 }),
        )
        .mockResolvedValueOnce(
          new Response(
            JSON.stringify({ decision: "admitted", units: [], skipped_unit_ids: [], estimated_cost: null, unpriced_count: 0 }),
            { status: 200 },
          ),
        )
        .mockResolvedValueOnce(new Response(JSON.stringify({}), { status: 200 }))
        .mockResolvedValueOnce(new Response(JSON.stringify({}), { status: 200 }))
        .mockResolvedValueOnce(new Response(null, { status: 204 }));
      vi.stubGlobal("fetch", fetchMock);

      const unitRes = await API.generateReferenceVideoUnit("proj", 1, "E1U1", {
        confirmed_request_duration_seconds: 12,
      });
      const batchRes = await API.generateReferenceVideoBatch("proj", 1, {
        unit_ids: ["E1U1", "E1U2"],
        confirmed_request_durations: { E1U1: 8 },
      });
      const previewRes = await API.previewReferenceVideoBatch("proj", 1, { unit_ids: ["E1U1"] });
      await API.precheckReferenceVideoDuration("proj", 1, "E1U1");
      await API.getCostEstimate("proj");
      await expect(API.deleteReferenceVideoUnit("proj", 1, "E1U1")).resolves.toBeUndefined();

      expect(unitRes.task_id).toBe("t-1");
      expect(JSON.parse(fetchMock.mock.calls[0][1].body as string)).toEqual({ confirmed_request_duration_seconds: 12 });
      expect(batchRes.decision).toBe("admitted");
      expect(fetchMock.mock.calls[1][0]).toContain("/projects/proj/reference-videos/episodes/1/units/generate-batch");
      expect(JSON.parse(fetchMock.mock.calls[1][1].body as string)).toEqual({
        unit_ids: ["E1U1", "E1U2"],
        confirmed_request_durations: { E1U1: 8 },
      });
      expect(previewRes.unpriced_count).toBe(0);
      expect(fetchMock.mock.calls[2][0]).toContain("/projects/proj/reference-videos/episodes/1/units/generate-batch/preview");
      expect(fetchMock.mock.calls[2][1].method).toBe("POST");
      expect(JSON.parse(fetchMock.mock.calls[2][1].body as string)).toEqual({ unit_ids: ["E1U1"] });
      expect(fetchMock.mock.calls[3][0]).toMatch(/\/units\/E1U1\/duration-precheck$/);
      expect(fetchMock.mock.calls[4][0]).toMatch(/\/cost-estimate$/);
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
      expect((fetchMock.mock.calls[0][1] as RequestInit).body).toBeInstanceOf(FormData);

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

    it("uploads shot media and reference unit video via multipart and throws detail on failure", async () => {
      const fetchMock = vi
        .fn()
        .mockResolvedValueOnce(mockResponse({ jsonData: { success: true, path: "storyboards/scene_E1S01.png", version: 2, asset_fingerprints: { "storyboards/scene_E1S01.png": 2 } } }))
        .mockResolvedValueOnce(mockResponse({ jsonData: { success: true, path: "reference_videos/unit-1.mp4", version: 1, asset_fingerprints: {} } }))
        .mockResolvedValueOnce(mockResponse({ ok: false, statusText: "Bad Request", jsonData: { detail: "不支持的视频格式" } }));
      vi.stubGlobal("fetch", fetchMock);

      const shot = await API.uploadShotMedia("my project", "scripts/ep 1.json", "E1S01", "storyboard", new File(["img"], "b.png"));
      expect(shot.version).toBe(2);
      expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/projects/my%20project/shots/E1S01/upload/storyboard?script_file=scripts%2Fep%201.json");
      expect((fetchMock.mock.calls[0][1] as RequestInit).body).toBeInstanceOf(FormData);

      const clip = new File(["vid"], "clip.mp4", { type: "video/mp4" });
      expect((await API.uploadReferenceUnitVideo("demo", 1, "unit-1", clip)).path).toBe("reference_videos/unit-1.mp4");
      await expect(API.uploadReferenceUnitVideo("demo", 1, "unit-1", clip)).rejects.toThrow("不支持的视频格式");
    });

    it("reads source text, falls back to statusText on non-JSON error, and fetches market entry icons as blobs", async () => {
      const blob = new Blob(["png"], { type: "image/png" });
      const fetchMock = vi
        .fn()
        .mockResolvedValueOnce(mockResponse({ textData: "source content" }))
        .mockResolvedValueOnce(mockResponse({ ok: false, statusText: "Not Found", jsonError: new Error("invalid json") }))
        .mockResolvedValueOnce(mockResponse({ blobData: blob }))
        .mockResolvedValueOnce(mockResponse({ ok: false, status: 502, jsonData: { detail: "无法取回" } }));
      vi.stubGlobal("fetch", fetchMock);

      await expect(API.getSourceContent("demo", "source.txt")).resolves.toBe("source content");
      await expect(API.getSourceContent("demo", "missing.txt")).rejects.toThrow("Not Found");
      await expect(API.getMarketEntryIcon(3, "kling-master", "1.0.0+b")).resolves.toBe(blob);
      expect(fetchMock.mock.calls[2][0]).toBe("/api/v1/market/sources/3/entries/kling-master/icon?v=1.0.0%2Bb");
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

    it("downloads diagnostics & presentation bundles with Content-Disposition fallback, 401 redirect, and HTTP error", async () => {
      const zip = new Blob(["zip-bytes"], { type: "application/zip" });
      const fetchMock = vi
        .fn()
        .mockResolvedValueOnce(mockResponse({ blobData: zip, headers: { "Content-Disposition": 'attachment; filename="arcreel-diagnostics-2026.zip"' } }))
        .mockResolvedValueOnce(mockResponse({ blobData: zip }))
        .mockResolvedValueOnce(mockResponse({ blobData: zip, headers: { "Content-Disposition": 'attachment; filename="E1S01_presentation.zip"' } }))
        .mockResolvedValueOnce(mockResponse({ ok: false, status: 500, statusText: "Internal Server Error", textData: "boom" }))
        .mockResolvedValueOnce(mockResponse({ ok: false, status: 401, statusText: "Unauthorized" }));
      vi.stubGlobal("fetch", fetchMock);

      expect(await API.downloadDiagnostics()).toEqual({ blob: zip, filename: "arcreel-diagnostics-2026.zip" });
      expect((await API.downloadDiagnostics()).filename).toBe("arcreel-diagnostics.zip");
      expect(
        await API.downloadPresentationBundle("demo", "reference_videos", "E1U01", { variant: "post_production", videoVersion: 7 }),
      ).toEqual({ blob: zip, filename: "E1S01_presentation.zip" });
      expect(fetchMock.mock.calls[2][0]).toBe(
        "/api/v1/projects/demo/presentations/reference_videos/E1U01/bundle?variant=post_production&video_version=7",
      );
      await expect(API.downloadDiagnostics()).rejects.toThrow();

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
        expect(JSON.parse(String(form.get("payload")))).toEqual(payload);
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

    it("openProjectEventStream subscribes with bearer header, dispatches named events, and ignores malformed JSON", async () => {
      setToken("jwt-1");
      const fake = stubSseFetch();
      const onSnapshot = vi.fn();
      const onChanges = vi.fn();
      const onProjectDeleted = vi.fn();
      const onAssistantSessionActivity = vi.fn();
      const onTaskProgress = vi.fn();
      const progress = { task_id: "id", phase: "waiting", seq: 1, model: "m" };

      const handle = API.openProjectEventStream({ projectName: "my project", onSnapshot, onChanges, onTaskProgress, onProjectDeleted, onAssistantSessionActivity });
      await flushStream();

      expect(fake.latest.url).toBe("/api/v1/projects/my%20project/events/stream");
      expect(fake.latest.url).not.toContain("token=");
      expect(fake.latest.headers.get("Authorization")).toBe("Bearer jwt-1");
      expect(fake.latest.headers.get("Accept")).toBe("text/event-stream");

      fake.latest.emit("snapshot", { fingerprint: "f1" });
      fake.latest.emit("changes", { fingerprint: "f2", changes: [] });
      fake.latest.emit("task_progress", progress);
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
      expect(onTaskProgress).toHaveBeenCalledWith(progress);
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

      await vi.advanceTimersByTimeAsync(1000);
      await flushStream();
      expect(fake.connections).toHaveLength(2);
      fake.latest.emit("snapshot", { fingerprint: "f2" });
      await flushStream();

      expect(onSnapshot.mock.calls.map(([payload]) => payload.fingerprint)).toEqual(["f1", "f2"]);
      handle.close();
    });

    it("openAssistantEntriesStream resumes with Last-Event-ID after a drop and stops permanently on 401", async () => {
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

  describe("Agent 记忆的两级路径与正文契约", () => {
    it("routes user/project scopes, reads and writes text/plain verbatim, and clears/deletes on both levels", async () => {
      const fetchMock = vi
        .fn()
        .mockResolvedValueOnce(new Response(JSON.stringify({ path: "/m", index: {}, files: [] }), { status: 200 }))
        .mockResolvedValueOnce(new Response(JSON.stringify({ path: "/m", index: {}, files: [] }), { status: 200 }))
        .mockResolvedValueOnce(new Response("---\nname: tone\n---\n正文", { status: 200, headers: { "Content-Type": "text/plain; charset=utf-8" } }))
        .mockResolvedValueOnce(new Response(JSON.stringify({ name: "tone.md" }), { status: 200 }))
        .mockResolvedValueOnce(new Response(JSON.stringify({ cleared: true }), { status: 200 }))
        .mockResolvedValueOnce(new Response(JSON.stringify({ cleared: true }), { status: 200 }))
        .mockResolvedValueOnce(new Response(JSON.stringify({ name: "MEMORY.md" }), { status: 200 }));
      vi.stubGlobal("fetch", fetchMock);

      await API.getAgentMemory({ level: "user" });
      await API.getAgentMemory({ level: "project", projectName: "my project" });
      const content = await API.getAgentMemoryFile({ level: "user" }, "tone.md");
      await API.saveAgentMemoryFile({ level: "project", projectName: "demo" }, "tone.md", "正文");
      await API.clearAgentMemory({ level: "user" });
      await API.clearAgentMemory({ level: "project", projectName: "demo" });
      await API.deleteAgentMemoryFile({ level: "user" }, "MEMORY.md");

      expect(content).toBe("---\nname: tone\n---\n正文");
      expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
        "/api/v1/agent/memory",
        "/api/v1/projects/my%20project/agent-memory",
        "/api/v1/agent/memory/files/tone.md",
        "/api/v1/projects/demo/agent-memory/files/tone.md",
        "/api/v1/agent/memory/clear",
        "/api/v1/projects/demo/agent-memory/clear",
        "/api/v1/agent/memory/files/MEMORY.md",
      ]);
      const saveInit = fetchMock.mock.calls[3][1] as RequestInit;
      expect(saveInit.method).toBe("PUT");
      expect(saveInit.body).toBe("正文");
      expect(new Headers(saveInit.headers).get("Content-Type")).toBe("text/plain");
      expect((fetchMock.mock.calls[6][1] as RequestInit).method).toBe("DELETE");
    });

    it("rejects on 404 for both project and user memory files instead of resolving JSON error body as content", async () => {
      const fetchMock = vi
        .fn()
        .mockResolvedValueOnce(new Response(JSON.stringify({ detail: "记忆文件不存在" }), { status: 404 }))
        .mockResolvedValueOnce(new Response(JSON.stringify({ detail: "记忆文件不存在" }), { status: 404 }));
      vi.stubGlobal("fetch", fetchMock);

      await expect(
        API.getAgentMemoryFile({ level: "project", projectName: "demo" }, "missing.md"),
      ).rejects.toThrow("记忆文件不存在");
      await expect(
        API.getAgentMemoryFile({ level: "user" }, "missing.md"),
      ).rejects.toThrow("记忆文件不存在");
    });
  });
});
