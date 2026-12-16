import {
  Color, NoBlending, ShaderMaterial, WebGLRenderTarget,
  type Material, type Mesh, type Object3D, type Scene, type Side, type WebGLRenderer,
} from "three";
import type { PassFrame } from "./pose";

export interface VisibilityFrame extends PassFrame {
  renderer: WebGLRenderer;
  scene: Scene;
}

// One non-MSAA draw: RGB holds linear view distance in 24 bits, alpha the winning
// instance. No colour conversion or blending, even at overlapping silhouettes.
function visibilityMaterial(label: number, side: Side, far: number) {
  return new ShaderMaterial({
    side,
    blending: NoBlending,
    toneMapped: false,
    uniforms: { label: { value: label }, farZ: { value: far } },
    vertexShader: `
      #include <common>
      #include <batching_pars_vertex>
      #include <morphtarget_pars_vertex>
      #include <skinning_pars_vertex>
      #include <logdepthbuf_pars_vertex>
      varying float viewDepth;
      void main() {
        #include <batching_vertex>
        #include <skinbase_vertex>
        #include <morphinstance_vertex>
        #include <begin_vertex>
        #include <morphtarget_vertex>
        #include <skinning_vertex>
        #include <project_vertex>
        #include <logdepthbuf_vertex>
        viewDepth = -mvPosition.z;
      }`,
    fragmentShader: `
      #include <logdepthbuf_pars_fragment>
      uniform float label;
      uniform float farZ;
      varying float viewDepth;
      void main() {
        #include <logdepthbuf_fragment>
        uint z = uint(round(clamp(viewDepth / farZ, 0., 1.) * 16777215.));
        gl_FragColor = vec4(float(z >> 16u), float((z >> 8u) & 255u), float(z & 255u), label) / 255.;
      }`,
  });
}

function rootLabels({ roots, scene }: VisibilityFrame) {
  if (roots.size > 254) throw new RangeError("At most 254 instance roots per capture");
  const labels = new Map<Object3D, number>();
  for (const root of roots.values()) {
    if (labels.has(root)) throw new Error("Duplicate instance root");
    labels.set(root, labels.size + 1);
  }
  for (const root of labels.keys()) {
    let parent = root.parent;
    while (parent && parent !== scene) {
      if (labels.has(parent)) throw new Error("Nested instance roots");
      parent = parent.parent;
    }
    if (!parent) throw new Error("Instance root outside scene");
  }
  return labels;
}

function renderVisibility(frame: VisibilityFrame) {
  const { renderer, scene, camera, width, height } = frame;
  const labels = rootLabels(frame);
  const materials = new Map<string, ShaderMaterial>();
  const originals = new Map<Mesh, Mesh["material"]>();
  const layers = new Map<Object3D, number>();
  const { background, overrideMaterial } = scene;
  const { autoClear, autoClearColor, autoClearDepth } = renderer;
  const clearColor = renderer.getClearColor(new Color());
  const clearAlpha = renderer.getClearAlpha();
  const shadows = renderer.shadowMap.enabled;
  const xr = renderer.xr.enabled;
  const previous = renderer.getRenderTarget();
  const face = renderer.getActiveCubeFace();
  const level = renderer.getActiveMipmapLevel();
  const target = new WebGLRenderTarget(width, height, { samples: 0 });
  try {
    scene.traverseVisible((object) => {
      // TransformControls updates its handle material colours during updateMatrixWorld,
      // even when the capture camera ignores the editor layer.
      if (!camera.layers.test(object.layers)) return;
      if (!("isMesh" in object)) {
        // Helpers must not paint labels or hide a mesh attached to them.
        if ("isLine" in object || "isPoints" in object || "isSprite" in object) {
          layers.set(object, object.layers.mask);
          object.layers.mask = 0;
        }
        return;
      }
      const mesh = object as Mesh;
      let owner: Object3D | null = mesh;
      while (owner && !labels.has(owner)) owner = owner.parent;
      const label = owner ? labels.get(owner)! : 255;
      const replace = (source: Material) => {
        if (!source.visible) return source;
        const key = `${label}:${source.side}`;
        let material = materials.get(key);
        if (!material) {
          material = visibilityMaterial(label, source.side, camera.far);
          materials.set(key, material);
        }
        return material;
      };
      originals.set(mesh, mesh.material);
      mesh.material = Array.isArray(mesh.material) ? mesh.material.map(replace) : replace(mesh.material);
    });
    scene.background = null;
    scene.overrideMaterial = null;
    renderer.xr.enabled = false;
    renderer.shadowMap.enabled = false;
    renderer.autoClear = renderer.autoClearColor = renderer.autoClearDepth = true;
    renderer.setClearColor(0, 0);
    // setRenderTarget switches viewport/scissor without resizing the editor's canvas.
    renderer.setRenderTarget(target);
    camera.updateWorldMatrix(true, false);
    renderer.render(scene, camera);
    const pixels = new Uint8Array(width * height * 4);
    renderer.readRenderTargetPixels(target, 0, 0, width, height, pixels);
    return pixels;
  } finally {
    for (const [mesh, material] of originals) mesh.material = material;
    for (const [object, mask] of layers) object.layers.mask = mask;
    scene.background = background;
    scene.overrideMaterial = overrideMaterial;
    renderer.xr.enabled = xr;
    renderer.shadowMap.enabled = shadows;
    renderer.autoClear = autoClear;
    renderer.autoClearColor = autoClearColor;
    renderer.autoClearDepth = autoClearDepth;
    renderer.setClearColor(clearColor, clearAlpha);
    renderer.setRenderTarget(previous, face, level);
    target.dispose();
    for (const material of materials.values()) material.dispose();
  }
}

export function readVisibility(frame: VisibilityFrame) {
  const { width, height, mirror, camera, renderer } = frame;
  const max = renderer.capabilities.maxTextureSize;
  if (![width, height].every((n) => Number.isInteger(n) && n > 0 && n <= max)
    || width * height > 16_777_216 || !Number.isFinite(camera.far) || camera.far <= camera.near) {
    throw new RangeError("Invalid capture dimensions or camera bounds");
  }
  if (renderer.getContext().isContextLost()) throw new Error("WebGL context lost");
  const pixels = renderVisibility(frame);
  if (renderer.getContext().isContextLost()) throw new Error("WebGL context lost");
  const distances = new Float32Array(width * height);
  const labels = new Uint8Array(width * height);
  // WebGL starts at bottom left; PNG and projected joints start at top left.
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const src = 4 * ((height - y - 1) * width + x);
      const dst = y * width + (mirror ? width - x - 1 : x);
      labels[dst] = pixels[src + 3];
      const z = pixels[src] * 65536 + pixels[src + 1] * 256 + pixels[src + 2];
      distances[dst] = labels[dst] ? z / 0xffffff * camera.far : NaN;
    }
  }
  return { labels, distances };
}
