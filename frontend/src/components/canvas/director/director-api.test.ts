import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { directorApi } from "@/api/director";
import type { DirectorScene } from "@/types/director";

const shot = { projectName: "A B", episode: 3, resourceId: "1#2" };
const path = "/api/v1/projects/A%20B/episodes/3/shots/1%232/director";
const version = { binding_token: "abc", expected_revision: 0 };
const scene: DirectorScene = {
  schema_version: 1, aspect_ratio: "16:9", objects: [], active_camera_id: "wide",
  cameras: [{ id: "wide", vertical_fov: 40, position: [0, 1, 4], look_at: { point: [0, 1, 0] } }],
};

beforeEach(() => { vi.stubGlobal("localStorage", { getItem: () => null }); });
afterEach(() => { vi.unstubAllGlobals(); });

it("初次读取和保存只发当前分镜及版本，预览不上传图片", async () => {
  const fetch = vi.fn().mockImplementation(() => Response.json({ revision: 1 }));
  vi.stubGlobal("fetch", fetch);
  await directorApi.getScene(shot);
  await directorApi.saveDraft(shot, { ...version, scene });
  await directorApi.preview(shot, { ...version, expected_revision: 1, camera_id: "wide" });
  expect(fetch).toHaveBeenNthCalledWith(1, path, expect.anything());
  expect(fetch).toHaveBeenNthCalledWith(2, `${path}/draft`, expect.objectContaining({
    method: "PUT", body: JSON.stringify({ ...version, scene }),
  }));
  expect(fetch).toHaveBeenNthCalledWith(3, `${path}/preview`, expect.objectContaining({
    method: "POST", body: JSON.stringify({ ...version, expected_revision: 1, camera_id: "wide" }),
  }));
});

it("应用使用浏览器生成的 multipart 边界、PNG 和截图版本；移除携带剧本指纹", async () => {
  const fetch = vi.fn().mockImplementation(() => Response.json(null));
  vi.stubGlobal("fetch", fetch);
  const fields = { ...version, expected_revision: 1, camera_id: "wide", scene_digest: "s", expected_script_fingerprint: "fp" };
  await directorApi.apply(shot, fields, new Blob(["png"], { type: "image/png" }));
  const [url, init] = fetch.mock.calls[0] as [string, { body: FormData; headers: Headers }];
  expect(url).toBe(`${path}/apply`);
  expect(init.headers.has("Content-Type")).toBe(false);
  expect(Object.fromEntries(init.body)).toEqual({ ...fields, expected_revision: "1", image: expect.any(File) });
  expect((init.body.get("image") as File).type).toBe("image/png");
  expect(await directorApi.getApplied(shot)).toBeNull();
  await directorApi.remove(shot, "fp");
  expect(fetch.mock.calls[2][0]).toBe(`${path}/applied`);
  expect(fetch.mock.calls[2][1].method).toBe("DELETE");
  expect(fetch.mock.calls[2][1].headers.get("If-Match")).toBe("fp");
});
