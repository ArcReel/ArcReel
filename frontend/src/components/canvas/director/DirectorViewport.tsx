import { Component, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState, type ReactNode, type Ref } from "react";
import { Canvas, useFrame, useThree } from "@react-three/fiber";
import { DoubleSide, Layers, PerspectiveCamera, type Group } from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { TransformControls, type TransformControlsMode } from "three/addons/controls/TransformControls.js";
import { useTranslation } from "react-i18next";
import type { DirectorShot } from "@/api/director";
import type { DirectorCamera, DirectorScene } from "@/types/director";
import { ActorProxy } from "./ActorProxy";
import { DirectorEnvironmentView } from "./environment/EnvironmentView";
import { cameraFromView, FLOOR_LAYER, shootingCamera } from "./camera-model";
import { capturePNG, captureSize } from "./capture";
import { controlArchive, orderedRoots } from "./control-export";
import { captureDirectorPasses } from "./passes";
import { actorRig } from "./rig/pose";
import { transformObject } from "./scene-model";
import { withSampleTransforms } from "./sample-frame";
import { exportGlb } from "./export/frame-renderer";

export interface ViewControls {
  view: (preset: "front" | "top" | "reset") => void;
  camera: () => DirectorCamera;
  capture: (expected: DirectorScene) => Promise<Blob> | null;
  exportControls: () => Promise<Blob>;
  renderFrame: (sample: DirectorScene) => Promise<Blob>;
  exportGlb: (base: DirectorScene) => Promise<Blob>;
}

interface ViewportProps {
  shot: DirectorShot;
  onEnvironmentReady: (ready: boolean) => void;
  scene: DirectorScene;
  selected: string | null;
  select: (id: string) => void;
  edit: (scene: DirectorScene) => void;
  mode: TransformControlsMode;
  snap: boolean;
  controls: Ref<ViewControls>;
  onReady: (ready: boolean) => void;
}

// Only the director camera sees the grid and manipulator.
const helpers = new Layers();
helpers.set(1);
const floorLayers = new Layers();
floorLayers.set(FLOOR_LAYER);

function Stage({ shot, scene, selected, mode, snap, edit, select, controls, onReady, onEnvironmentReady }: ViewportProps) {
  const { camera, gl, scene: world, invalidate } = useThree();
  const nodes = useRef(new Map<string, Group>());
  const orbit = useRef<OrbitControls | null>(null);
  const gizmo = useRef<TransformControls | null>(null);
  const lens = useMemo(() => shootingCamera(scene), [scene]);

  useLayoutEffect(() => {
    camera.layers.enable(1);
    camera.layers.enable(FLOOR_LAYER);
    const transform = new TransformControls(camera, gl.domElement);
    const navigation = new OrbitControls(camera, gl.domElement);
    navigation.target.set(0, 0.85, 0);
    navigation.update();
    const helper = transform.getHelper();
    helper.traverse((node) => node.layers.set(1));
    transform.getRaycaster().layers.enable(1);
    world.add(helper);
    orbit.current = navigation;
    gizmo.current = transform;
    const redraw = () => invalidate();
    transform.addEventListener("dragging-changed", ({ value }) => { navigation.enabled = !value; });
    transform.addEventListener("change", redraw);
    navigation.addEventListener("change", redraw);
    return () => {
      world.remove(helper);
      transform.removeEventListener("change", redraw);
      navigation.removeEventListener("change", redraw);
      transform.dispose();
      navigation.dispose();
      gizmo.current = null;
      orbit.current = null;
    };
  }, [camera, gl, invalidate, world]);

  useLayoutEffect(() => {
    const transform = gizmo.current;
    if (!transform) return;
    const node = selected && nodes.current.get(selected);
    if (!node) {
      transform.detach();
      return;
    }
    transform.attach(node);
    transform.setMode(mode);
    transform.setTranslationSnap(snap ? 0.1 : null);
    transform.setRotationSnap(snap ? Math.PI / 12 : null);
    transform.setScaleSnap(snap ? 0.1 : null);
    // Three mutates the live object as the pointer moves. Commit just once,
    // so a drag, including the movement of its group, is one undo step.
    const commit = () => {
      node.scale.clampScalar(0.01, 1000);
      edit(transformObject(scene, selected, {
        position: node.position.toArray(),
        rotation: node.quaternion.normalize().toArray(),
        scale: node.scale.toArray(),
      }));
    };
    transform.addEventListener("mouseUp", commit);
    return () => transform.removeEventListener("mouseUp", commit);
  }, [edit, scene, selected, mode, snap]);

  useEffect(() => {
    const lost = () => onReady(false);
    const restored = () => { onReady(true); invalidate(); };
    gl.domElement.addEventListener("webglcontextlost", lost);
    gl.domElement.addEventListener("webglcontextrestored", restored);
    onReady(true);
    return () => {
      gl.domElement.removeEventListener("webglcontextlost", lost);
      gl.domElement.removeEventListener("webglcontextrestored", restored);
      onReady(false);
    };
  }, [gl, invalidate, onReady]);

  useImperativeHandle(controls, () => ({
    view(preset) {
      if (preset === "front") camera.position.set(0, 1, 6);
      else if (preset === "top") camera.position.set(0, 8, 0.001);
      else camera.position.set(3, 3, 6);
      orbit.current?.target.set(0, 0.85, 0);
      orbit.current?.update();
      invalidate();
    },
    camera: () => cameraFromView(camera as PerspectiveCamera, orbit.current!.target),
    capture(expected) {
      // Canvas is a separate React root. Never pair a frame from the previous
      // commit (or an unfinished gizmo drag) with a newer draft.
      if (scene !== expected || gizmo.current?.dragging) return null;
      return capturePNG(gl, world, scene);
    },
    renderFrame(sample) {
      if (gizmo.current?.dragging) throw new Error("TransformControls");
      return withSampleTransforms(sample, nodes.current, () => capturePNG(gl, world, sample));
    },
    exportGlb: (base) => exportGlb(world, base),
    async exportControls() {
      if (gizmo.current?.dragging || gl.getContext().isContextLost()) throw new Error("WebGL 2");
      const roots = orderedRoots(scene, nodes.current);
      const poses = new Map(scene.objects.flatMap((actor) =>
        actor.kind === "actor" && roots.has(actor.id) ? [[actor.id, actorRig(actor)] as const] : [],
      ));
      const [width, height] = captureSize(scene.aspect_ratio, 1024);
      const camera = shootingCamera(scene);
      camera.layers.disable(FLOOR_LAYER);
      const frame = await captureDirectorPasses({
        renderer: gl, scene: world, camera, width, height, roots, poses,
      });
      return controlArchive(scene, frame);
    },
  }), [camera, gl, world, scene, invalidate]);

  useFrame(({ size }) => {
    const { width, height } = size;
    const w = Math.min(width * 0.42, 360, height * 0.45 * lens.aspect);
    const h = w / lens.aspect;
    const x = width - w - 12;
    const y = height - h - 12;
    gl.setViewport(0, 0, width, height);
    gl.render(world, camera);
    try {
      gl.setScissorTest(true);
      gl.setScissor(x, y, w, h);
      gl.setViewport(x, y, w, h);
      gl.render(world, lens);
    } finally {
      gl.setScissorTest(false);
      gl.setViewport(0, 0, width, height);
    }
  }, 1);

  /* eslint-disable react/no-unknown-property -- Three Fiber 在此渲染 Three.js 对象而非 DOM，专用属性由 ThreeElements 校验。 */
  return (
    <>
      <DirectorEnvironmentView scene={scene} shot={shot} onReady={onEnvironmentReady} />
      <gridHelper args={[30, 60]} layers={helpers} />
      {!scene.environment?.panorama && <mesh layers={floorLayers} rotation={[-Math.PI / 2, 0, 0]} position={[0, -0.01, 0]}>
        <planeGeometry args={[60, 60]} />
        <meshStandardMaterial color={0xb9c0c7} />
      </mesh>}
      {scene.objects.map((o, index) => o.hidden ? null : (
        <group
          key={o.id}
          userData={{ directorId: o.id }}
          ref={(node) => {
            if (node) nodes.current.set(o.id, node);
            else nodes.current.delete(o.id);
          }}
          position={o.position} quaternion={o.rotation} scale={o.scale}
          onClick={(event) => {
            event.stopPropagation();
            if (event.delta < 3) select(o.id);
          }}
        >
          {o.kind === "actor" ? <ActorProxy actor={o} variant={index} /> : (
            <mesh position={[0, 0.5, 0]}>
              {o.kind === "box" ? <boxGeometry /> : o.kind === "plane" ? <planeGeometry /> :
                <cylinderGeometry args={[0.5, 0.5, 1, 32]} />}
              <meshStandardMaterial color={0xe5dfd7} side={DoubleSide} />
            </mesh>
          )}
        </group>
      ))}
    </>
  );
  /* eslint-enable react/no-unknown-property */
}

// Some browsers expose the WebGL2 constructor even when GPU policy denies
// context creation. Reuse the real Canvas attempt instead of probing a second context.
class WebGLBoundary extends Component<{ children: ReactNode; fallback: ReactNode }> {
  state = { unavailable: false };

  static getDerivedStateFromError(error: unknown) {
    if (!(error instanceof Error) || !/webgl/i.test(error.message)) throw error;
    return { unavailable: true };
  }

  render() {
    return this.state.unavailable ? this.props.fallback : this.props.children;
  }
}

export function DirectorViewport(props: ViewportProps) {
  const { t } = useTranslation("dashboard");
  const [lost, setLost] = useState(false);
  const { onReady } = props;
  const notify = useMemo(() => (ready: boolean) => {
    setLost(!ready);
    onReady(ready);
  }, [onReady]);
  return (
    <WebGLBoundary fallback={<p role="alert" className="p-4 text-warn">{t("director_no_webgl")}</p>}>
      <div className="relative min-h-72 min-w-0 flex-1 overflow-hidden bg-muted">
        <Canvas
          flat frameloop="demand" dpr={[1, 2]}
          camera={{ position: [3, 3, 6], fov: 40, near: 0.02, far: 4000 }}
          aria-label={t("director_view")}
        >
          <Stage {...props} onReady={notify} />
        </Canvas>
        <p className="pointer-events-none absolute bottom-3 left-3 rounded-md bg-popover px-2 py-1 text-xs text-popover-foreground">
          {lost ? t("director_no_webgl") : t("director_view_help")}
        </p>
      </div>
    </WebGLBoundary>
  );
}
