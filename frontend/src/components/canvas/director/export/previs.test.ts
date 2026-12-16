import { BoxGeometry, Group, Mesh, MeshStandardMaterial, Scene } from "three";
import { expect, it, vi } from "vitest";
import { initialScene } from "../layout-presets";
import { emptyMotion } from "../motion/tracks";
import { cameraExchange, exportGlb, frameCount, renderFrames } from "./frame-renderer";
import { encodePrevis } from "./encoder";

function moving() {
  const scene = initialScene("16:9", ["actor"]);
  scene.motion = emptyMotion();
  scene.motion.markers = [0, 1200, 5000];
  for (const target_id of [scene.active_camera_id, scene.objects[0].id]) {
    scene.motion.tracks.push({
      target_id, property: "position", interpolation: "linear",
      keyframes: [{ time_ms: 0, value: [0, 1, 3] }, { time_ms: 5000, value: [5, 1, 3] }],
    });
  }
  return scene;
}

it("renders exactly [0, 5) at 24 fps and preserves fractional millisecond times", async () => {
  const scene = moving();
  const times: number[] = [];
  const png = new Blob(["png"], { type: "image/png" });
  for await (const frame of renderFrames(scene, async (sample) => {
    times.push(sample.objects[0].position[0]);
    return png;
  }, new AbortController().signal)) {
    expect(frame).toBe(png);
  }
  expect(times).toHaveLength(120);
  times.forEach((time, index) => expect(time).toBeCloseTo(index / 24, 12));
  expect(scene).toEqual(expect.objectContaining({ active_camera_id: "wide" }));
  expect(frameCount(5001)).toBe(121);
  expect(() => frameCount(30_001)).toThrow();
  expect(() => frameCount(0)).toThrow();
});

it("exchanges marker times and camera samples in the same convention as GLB", () => {
  const exchange = cameraExchange(moving());
  expect(exchange).toMatchObject({ fps: 24, markers_ms: [0, 1200, 5000], aspect_ratio: "16:9", unit: "m" });
  expect(exchange.frames).toHaveLength(120);
  expect(exchange.frames[119].position[0]).toBeCloseTo(119 / 24, 12);
  expect(exchange.frames[119].time_s).toBe(119 / 24);
});

it("exports a binary glTF camera and animated roots without mutating the live world or including helpers", async ({ onTestFinished }) => {
  // Node has Blob but lacks the async FileReader used by Three's binary writer.
  vi.stubGlobal("FileReader", class {
    result?: ArrayBuffer;
    onloadend?: () => void;
    async readAsArrayBuffer(blob: Blob) {
      this.result = await blob.arrayBuffer();
      this.onloadend?.();
    }
  });
  onTestFinished(() => { vi.unstubAllGlobals(); });
  const scene = moving();
  const world = new Scene();
  const root = new Group();
  root.userData.directorId = scene.objects[0].id;
  root.add(new Mesh(new BoxGeometry(), new MeshStandardMaterial()));
  const environment = new Group();
  environment.name = "background model";
  environment.add(new Mesh(new BoxGeometry(), new MeshStandardMaterial()));
  const helper = new Group();
  helper.name = "gizmo";
  helper.layers.set(1);
  world.add(helper, environment, root);
  const blob = await exportGlb(world, scene);
  const raw = await blob.arrayBuffer();
  const view = new DataView(raw);
  expect(view.getUint32(0, true)).toBe(0x46546c67);
  const json = JSON.parse(new TextDecoder().decode(raw.slice(20, 20 + view.getUint32(12, true))));
  expect(json.cameras[0].perspective.aspectRatio).toBeCloseTo(16 / 9);
  expect(json.cameras[0].perspective.yfov).toBeCloseTo(40 * Math.PI / 180);
  expect(json.animations[0].channels.length).toBeGreaterThanOrEqual(3);
  expect(JSON.stringify(json)).not.toContain("gizmo");
  expect(JSON.stringify(json)).toContain("background model");
  expect(root.parent).toBe(world);
  expect(root.position.toArray()).toEqual([0, 0, 0]);
  expect(world.children).toHaveLength(3);
});

const shot = { projectName: "demo", episode: 1, resourceId: "E1S01" };

it("sends a single length-prefixed sequence when WebCodecs is unavailable", async ({ onTestFinished }) => {
  vi.stubGlobal("localStorage", { getItem: () => null });
  onTestFinished(() => { vi.unstubAllGlobals(); });
  const scene = moving();
  scene.motion!.duration_ms = 80;
  const post = vi.spyOn(globalThis, "fetch").mockResolvedValue(
    new Response(new Blob(["MP4"], { type: "video/mp4" })),
  );
  const controller = new AbortController();
  const png = new Blob(["png"], { type: "image/png" });
  const video = await encodePrevis(shot, scene, async () => png, controller.signal);
  expect(video.type).toBe("video/mp4");
  expect(post).toHaveBeenCalledTimes(1);
  const [url, options] = post.mock.calls[0];
  expect(url).toBe("/api/v1/projects/demo/episodes/1/shots/E1S01/director/previs?width=1280&height=720&duration_ms=80");
  expect(options?.signal).toBe(controller.signal);
  expect(await (options?.body as Blob).text()).toBe("\0\0\0\x03png".repeat(2));
});

it.each(["abort", "error"])("does not submit partial frames on %s", async (mode) => {
  const controller = new AbortController();
  const post = vi.spyOn(globalThis, "fetch");
  const render = vi.fn(async () => {
    if (mode === "error") throw new Error("failed render");
    controller.abort();
    return new Blob(["png"], { type: "image/png" });
  });
  try {
    await expect(encodePrevis(shot, moving(), render, controller.signal)).rejects.toThrow();
    expect(render).toHaveBeenCalledTimes(1);
    expect(post).not.toHaveBeenCalled();
  } finally {
    post.mockRestore();
  }
});
