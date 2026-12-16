/* eslint-disable react/no-unknown-property -- React Three Fiber 渲染的是 Three.js 对象，不是 DOM 元素。 */
import { useEffect, useEffectEvent, useLayoutEffect, useState } from "react";
import { useThree } from "@react-three/fiber";
import { Color, Group, MathUtils, Texture } from "three";
import { useTranslation } from "react-i18next";
import type { DirectorShot } from "@/api/director";
import { useAppStore } from "@/stores/app-store";
import type { DirectorScene } from "@/types/director";
import { Crowd } from "./Crowd";
import { disposeMedia, importsEndpoint, loadMedia } from "./loader";

function useMedia({ projectName, episode, resourceId }: DirectorShot, file?: string | null) {
  const { t } = useTranslation("directorEnvironment");
  const showError = useEffectEvent(() => useAppStore.getState().pushToast(t("loadFailed"), "error"));
  const [loaded, setLoaded] = useState<{ key: string; media: Group | Texture } | null>(null);
  const key = `${importsEndpoint({ projectName, episode, resourceId })}/${file}`;
  // Once a selection changes, its GPU resources are disposed. Undo must never
  // briefly reuse the disposed object while the same file is being fetched.
  if (loaded && loaded.key !== key) setLoaded(null);
  useEffect(() => {
    if (!file) return;
    const controller = new AbortController();
    let active: Group | Texture | undefined;
    void loadMedia({ projectName, episode, resourceId }, file, controller.signal).then((media) => {
      if (controller.signal.aborted) {
        disposeMedia(media);
        return;
      }
      active = media;
      setLoaded({ key, media });
    }, () => {
      if (!controller.signal.aborted) showError();
    });
    return () => {
      controller.abort();
      if (active) disposeMedia(active);
    };
  }, [projectName, episode, resourceId, key, file]);
  return loaded?.key === key ? loaded.media : null;
}

export function DirectorEnvironmentView({ shot, scene, onReady }: {
  shot: DirectorShot;
  scene: DirectorScene;
  onReady?: (ready: boolean) => void;
}) {
  const get = useThree((state) => state.get);
  const { model, scale = 1, panorama, rotation = 0, brightness = 1, light = 1, crowd } = scene.environment ?? {};
  const modelGroup = useMedia(shot, model);
  const background = useMedia(shot, panorama);
  const ready = (!model || modelGroup instanceof Group) && (!panorama || background instanceof Texture);
  useLayoutEffect(() => {
    onReady?.(ready);
    return () => onReady?.(false);
  }, [onReady, ready]);

  useLayoutEffect(() => {
    const { scene: world, invalidate } = get();
    const previous = world.background;
    const intensity = world.backgroundIntensity;
    const angle = world.backgroundRotation.y;
    // Scene.background is sampled by direction only; the panorama has no depth or parallax.
    world.background = background instanceof Texture ? background : new Color(0xe0e3e7);
    world.backgroundRotation.y = MathUtils.degToRad(rotation);
    world.backgroundIntensity = brightness;
    invalidate();
    return () => {
      world.background = previous;
      world.backgroundRotation.y = angle;
      world.backgroundIntensity = intensity;
    };
  }, [get, background, rotation, brightness]);

  return (
    <>
      <hemisphereLight intensity={1.8 * light} />
      <directionalLight position={[4, 8, 5]} intensity={2.4 * light} />
      {modelGroup instanceof Group && <group scale={scale}><primitive object={modelGroup} /></group>}
      {crowd && <Crowd settings={crowd} />}
    </>
  );
}
