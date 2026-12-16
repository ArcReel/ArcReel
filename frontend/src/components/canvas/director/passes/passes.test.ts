import {
  Color, Group, Mesh, MeshBasicMaterial, Object3D, OrthographicCamera, PerspectiveCamera,
  Scene, Vector3, WebGLRenderTarget, type WebGLRenderer,
} from "three";
import { describe, expect, it } from "vitest";

import { depthPixels } from "./depth";
import { captureDirectorPasses, type DirectorPassOptions } from "./index";
import { maskPixels } from "./mask";
import { projectPose } from "./pose";

describe("director depth", () => {
  it("keeps black for empty pixels and linearly spaces equal distances", () => {
    const { rgba, range } = depthPixels(Float32Array.of(NaN, 2, 5, 8));
    expect(range).toEqual([2, 8]);
    expect([...rgba]).toEqual([
      0, 0, 0, 255, 255, 255, 255, 255, 158, 158, 158, 255, 61, 61, 61, 255,
    ]);
  });

  it("can freeze and clamp the range across shots, even for a single plane", () => {
    expect([...depthPixels(Float32Array.of(1, 4, 10), [2, 6]).rgba.filter((_, i) => i % 4 === 0)])
      .toEqual([255, 158, 61]);
    expect(depthPixels(Float32Array.of(2, 2)).rgba[0]).toBeGreaterThan(0);
    expect([...depthPixels(Float32Array.of(NaN)).rgba]).toEqual([0, 0, 0, 255]);
    expect(() => depthPixels(Float32Array.of(1), [2, 2])).toThrow(RangeError);
  });
});

it("preserves RGB slots across pages, including completely occluded instances", () => {
  const labels = Uint8Array.of(0, 1, 3, 4, 255);
  expect([...maskPixels(labels, 0)]).toEqual([
    0, 0, 0, 255, 255, 0, 0, 255, 0, 0, 255, 255, 0, 0, 0, 255, 0, 0, 0, 255,
  ]);
  expect([...maskPixels(labels, 3)]).toEqual([
    0, 0, 0, 255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 0, 0, 255, 0, 0, 0, 255,
  ]);
});

describe("director pose", () => {
  const width = 120;
  const height = 60;
  const camera = new PerspectiveCamera(90, 2, 0.1, 12);
  const mount = new Group();
  mount.position.set(1, 0, 4);
  mount.add(camera);
  const root = new Group();
  root.position.set(1, 0, 1);
  root.scale.setScalar(2);
  const hand = new Object3D();
  hand.position.set(1, 0.5, 0);
  root.add(hand);
  const roots = new Map([["actor", root]]);
  const poses = new Map([["actor", {
    joints: { elbow: new Vector3(-1, 0.5, 0), hand, behind: new Vector3(0, 0, 2) },
    bones: [["elbow", "hand"]] as const,
  }]]);
  const frame = { camera, width, height, roots, poses };

  it("projects local and attached joints through parent transforms; excludes behind-camera points", () => {
    const labels = new Uint8Array(width * height).fill(1);
    const { joints } = projectPose(frame, labels);
    expect(joints.actor.elbow.x).toBeCloseTo(40);
    expect(joints.actor.hand.x).toBeCloseTo(80);
    expect(joints.actor.hand.y).toBeCloseTo(20);
    expect(joints.actor.hand.depth).toBeCloseTo(3);
    expect(joints.actor.behind).toBeUndefined();
    const mirrored = projectPose({ ...frame, mirror: true }, labels);
    expect(mirrored.joints.actor.hand.x).toBeCloseTo(40);
    expect(mirrored.joints.actor.hand.y).toBeCloseTo(20);
    expect(hand.position.toArray()).toEqual([1, 0.5, 0]);
  });

  it("clips lines and reports visibility against the foremost instance, not draw order", () => {
    const labels = new Uint8Array(width * height).fill(1);
    for (let i = 0; i < labels.length; i++) {
      if (i % width >= 55 && i % width < 85) labels[i] = 2;
    }
    const { rgba, joints } = projectPose(frame, labels);
    const rgb = (x: number) => [...rgba.slice(4 * (width * 20 + x), 4 * (width * 20 + x) + 3)];
    expect(joints.actor.elbow.visible).toBe(true);
    expect(joints.actor.hand.visible).toBe(false);
    expect(rgb(50)).not.toEqual([0, 0, 0]);
    expect(rgb(60)).toEqual([0, 0, 0]);
    expect(rgb(80)).toEqual([0, 0, 0]);
  });

  it("uses the supplied orthographic frustum and never wraps off-screen joints into the next row", () => {
    const ortho = new OrthographicCamera(-1, 1, 1, -1, 0, 10);
    ortho.position.set(1, 1, 4);
    const { joints } = projectPose({ ...frame, camera: ortho }, new Uint8Array(width * height).fill(1));
    expect(joints.actor.hand).toMatchObject({ x: 180, y: 30, visible: false });
  });

  it("accepts local tuple coordinates used by the director's proxy geometry", () => {
    const rig = { joints: { hand: [1, 0.5, 0] as const }, bones: [] };
    const { joints } = projectPose(
      { ...frame, poses: new Map([["actor", rig]]) }, new Uint8Array(width * height).fill(1),
    );
    expect(joints.actor.hand.x).toBeCloseTo(80);
    expect(joints.actor.hand.y).toBeCloseTo(20);
  });
});

it("rejects context loss during readback instead of encoding a black frame, restoring editor state", async () => {
  const scene = new Scene();
  const background = scene.background = new Color(0xffffff);
  const override = scene.overrideMaterial = new MeshBasicMaterial();
  const mesh = new Mesh();
  const material = mesh.material;
  const handle = new Mesh();
  handle.layers.set(1);
  const handleMaterial = handle.material;
  scene.add(mesh, handle);
  const original = new WebGLRenderTarget();
  let target = original;
  let lost = false;
  // Only the WebGL boundary is simulated in Node. The scene, materials and camera are real.
  const renderer = {
    capabilities: { maxTextureSize: 1024 },
    getContext: () => ({ isContextLost: () => lost }),
    getClearColor: () => new Color(), getClearAlpha: () => 0.5, setClearColor() {},
    autoClear: false, autoClearColor: true, autoClearDepth: false,
    shadowMap: { enabled: true }, xr: { enabled: false },
    getRenderTarget: () => target, setRenderTarget: (next: WebGLRenderTarget) => { target = next; },
    getActiveCubeFace: () => 0, getActiveMipmapLevel: () => 0,
    render() {
      // Gizmos update their material colour when Three updates the scene graph.
      expect(handle.material).toBe(handleMaterial);
    },
    readRenderTargetPixels() { lost = true; },
  } as unknown as WebGLRenderer;
  const frame: DirectorPassOptions = {
    scene, renderer, camera: new PerspectiveCamera(), width: 8, height: 8,
    roots: new Map([["actor", mesh]]),
  };
  await expect(captureDirectorPasses(frame)).rejects.toThrow("WebGL context lost");
  expect(target).toBe(original);
  expect(scene.background).toBe(background);
  expect(scene.overrideMaterial).toBe(override);
  expect(mesh.material).toBe(material);
  expect(renderer).toMatchObject({
    autoClear: false, autoClearColor: true, autoClearDepth: false, shadowMap: { enabled: true },
  });
});
