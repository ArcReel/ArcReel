import { PerspectiveCamera, Vector3, Vector4, type WebGLRenderer } from "three";
import { expect, it, vi } from "vitest";
import { initialScene } from "./layout-presets";
import { shootingCamera, cameraFromView } from "./camera-model";
import { captureSize, withOutputTarget } from "./capture";

it("按机位和画幅投影，反侧拍摄左右翻转，小 FOV 放大主体", () => {
  const scene = initialScene("16:9", []);
  const camera = scene.cameras[0];
  camera.position = [0, 1, 5];
  camera.look_at = { point: [0, 1, 0] };
  const project = (x: number) => new Vector3(x, 1, 0).project(shootingCamera(scene));
  expect(project(0).x).toBeCloseTo(0);
  expect(project(0).y).toBeCloseTo(0);
  expect(project(-1).x).toBeLessThan(0);
  const right = project(1).x;
  expect(right).toBeGreaterThan(0);
  scene.aspect_ratio = "9:16";
  expect(project(1).x).toBeGreaterThan(right);
  const portrait = project(1).x;
  camera.vertical_fov = 20;
  expect(project(1).x).toBeGreaterThan(portrait);
  camera.position[2] = -5;
  expect(project(1).x).toBeLessThan(0);
});

it("从导演视角建立机位后继续旋转视角不会修改机位", () => {
  const view = new PerspectiveCamera(40, 1);
  view.position.set(1, 2, 5);
  const target = new Vector3(0, 1, 2);
  const camera = cameraFromView(view, target);
  view.position.set(4, 4, 9);
  target.set(0, 0, 0);
  expect(camera.position).toEqual([1, 2, 5]);
  expect(camera.look_at).toEqual({ point: [0, 1, 2] });
});

it("输出尺寸独立于视口和 DPR，渲染失败仍恢复原目标与裁剪状态", () => {
  expect(captureSize("16:9")).toEqual([1280, 720]);
  expect(captureSize("9:16")).toEqual([720, 1280]);
  expect(captureSize("1920:1080", 1024)).toEqual([1024, 576]);
  const [w, h] = captureSize("21:9");
  expect(w * 9).toBe(h * 21);
  expect(w).toBeLessThanOrEqual(1280);
  const viewport = new Vector4(1, 2, 500, 250);
  const scissor = new Vector4(2, 4, 10, 20);
  const renderer = {
    getRenderTarget: () => null, setRenderTarget: vi.fn(),
    getViewport: () => viewport, setViewport: vi.fn(),
    getScissor: () => scissor, setScissor: vi.fn(),
    getScissorTest: () => true, setScissorTest: vi.fn(),
  };
  expect(() => withOutputTarget(renderer as unknown as WebGLRenderer, "9:16", () => {
    throw new Error("lost");
  })).toThrow("lost");
  expect(renderer.setRenderTarget).toHaveBeenLastCalledWith(null);
  expect(renderer.setViewport).toHaveBeenLastCalledWith(viewport);
  expect(renderer.setScissor).toHaveBeenLastCalledWith(scissor);
  expect(renderer.setScissorTest).toHaveBeenLastCalledWith(true);
});
