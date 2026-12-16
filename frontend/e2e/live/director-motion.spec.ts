import { execFile } from "node:child_process";
import { readFile } from "node:fs/promises";
import { promisify } from "node:util";
import { expect, test, type APIRequestContext } from "@playwright/test";

async function post(request: APIRequestContext, url: string, data?: unknown) {
  const result = await request.post(url, { data });
  expect(result.ok(), await result.text()).toBe(true);
}

test("director exports matched 24 fps camera, GLB and MP4 without publishing a shot video", async ({
  page, request,
}, testInfo) => {
  test.setTimeout(150_000);
  const name = "live-director-motion";
  const project = `/api/v1/projects/${name}`;
  await post(request, "/api/v1/onboarding/seen", {});
  await post(request, "/api/v1/projects", { name, title: name, content_mode: "narration", generation_mode: "storyboard" });
  await post(request, `${project}/episodes`, { title: "第一集", source_text: "向前移动。" });
  await post(request, `${project}/episodes/1/blank-script`);
  await post(request, `${project}/script-items`, { script_file: "episode_1.json", novel_text: "向前移动。" });
  const script = `${project}/scripts/episode_1.json`;
  const readScript = async () => await (await request.get(script)).json() as {
    script: { segments: { segment_id: string }[] };
  };
  const before = await readScript();
  const id = before.script.segments[0].segment_id;
  const url = `${project}/episodes/1/shots/${id}/director`;
  const state = await (await request.get(url)).json() as {
    binding_token: string; revision: number; aspect_ratio: string;
  };
  const save = await request.put(`${url}/draft`, { data: {
    binding_token: state.binding_token, expected_revision: state.revision,
    scene: {
      schema_version: 1, aspect_ratio: state.aspect_ratio, active_camera_id: "wide",
      objects: [{ id: "cube", kind: "box", position: [0, 0, 0], rotation: [0, 0, 0, 1], scale: [1, 1, 1] }],
      cameras: [{ id: "wide", position: [-1, 1.5, 5], look_at: { point: [0, 0.5, 0] }, vertical_fov: 40 }],
      motion: {
        schema_version: 1, duration_ms: 5000, follows: [], markers: [2500],
        tracks: [{
          target_id: "wide", property: "position", interpolation: "linear",
          keyframes: [{ time_ms: 0, value: [-1, 1.5, 5] }, { time_ms: 5000, value: [1, 1.5, 3] }],
        }],
      },
    },
  } });
  expect(save.ok(), await save.text()).toBe(true);

  const forceServer = process.env.PREVIS_FFMPEG === "1";
  if (forceServer) await page.addInitScript(() => { Object.defineProperty(window, "VideoEncoder", { value: undefined }); });
  const uploads: number[] = [];
  page.on("response", (response) => {
    if (new URL(response.url()).pathname === `${url}/previs`) uploads.push(response.status());
  });
  await page.goto(`/app/projects/${name}/episodes/1`, { waitUntil: "domcontentloaded" });
  const button = (label: string) => page.getByRole("button", { name: label, exact: true });
  await button("3D 导演台").click();
  await button("运动预演").click();
  const download = async (label: string, ext: string) => {
    const [file] = await Promise.all([page.waitForEvent("download"), button(label).click()]);
    expect(file.suggestedFilename()).toMatch(new RegExp(`\\.${ext}$`));
    const path = testInfo.outputPath(`previs.${ext}`);
    await file.saveAs(path);
    return path;
  };
  const json = await download("相机 JSON", "json");
  const camera = JSON.parse(await readFile(json, "utf-8")) as {
    frames: { time_s: number }[]; markers_ms: number[];
  };
  expect(camera.frames).toHaveLength(120);
  expect(camera.frames[119].time_s).toBe(119 / 24);
  expect(camera.markers_ms).toEqual([2500]);
  const glb = await download("片场 GLB", "glb");
  expect((await readFile(glb)).toString("ascii", 0, 4)).toBe("glTF");
  await button("导出预演 MP4").click();
  await button("取消导出").click();
  await expect(page.getByText("已取消导出", { exact: true })).toBeVisible();
  expect(uploads).toEqual([]);
  const mp4 = await readFile(await download("导出预演 MP4", "mp4"));
  if (forceServer || uploads.length) expect(uploads).toEqual([200]);
  expect(mp4.toString("ascii", 4, 8)).toBe("ftyp");
  const stsz = mp4.lastIndexOf("stsz");
  expect(stsz).toBeGreaterThan(0);
  expect(mp4.readUInt32BE(stsz + 12)).toBe(120);
  expect((await readScript()).script).toEqual(before.script);

  // Optional offline Blender check, no plug-in or remote render service required.
  if (process.env.PREVIS_BLENDER) {
    await promisify(execFile)(process.env.PREVIS_BLENDER, [
      "--background", "--factory-startup", "--python-exit-code", "1", "--python-expr", `
import bpy, json, sys
from pathlib import Path
from mathutils import Vector
glb, sidecar = sys.argv[-2:]
data = json.loads(Path(sidecar).read_text())
bpy.ops.wm.read_factory_settings(use_empty=True)
s = bpy.context.scene
s.render.fps = data['fps']
s.render.resolution_x, s.render.resolution_y = data['resolution']
s.render.resolution_percentage = 25
s.render.engine = 'BLENDER_WORKBENCH'
bpy.ops.import_scene.gltf(filepath=glb)
s.camera = next(o for o in s.objects if o.type == 'CAMERA')
def xyz(p): return Vector((p[0], -p[2], p[1]))
for i in (0, 119):
    s.frame_set(i)
    frame = data['frames'][i]
    m = s.camera.matrix_world
    assert (m.translation - xyz(frame['position'])).length < 1e-4
    direction = m.to_quaternion() @ Vector((0,0,-1))
    assert direction.dot((xyz(frame['target']) - m.translation).normalized()) > 0.99999
    s.render.filepath = str(Path(glb).with_name(f'frame-{i}.png'))
    bpy.ops.render.render(write_still=True)
`, "--", glb, json,
    ], { timeout: 60_000 });
    const [first, last] = await Promise.all([0, 119].map((i) => readFile(testInfo.outputPath(`frame-${i}.png`))));
    expect(first.equals(last)).toBe(false);
  }
});
