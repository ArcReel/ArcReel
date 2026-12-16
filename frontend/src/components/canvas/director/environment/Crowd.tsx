/* eslint-disable react/no-unknown-property -- React Three Fiber 的 Three.js 元素专用属性。 */
import { useLayoutEffect, useRef } from "react";
import { Matrix4, type InstancedMesh } from "three";
import type { DirectorCrowd } from "@/types/director-environment";

export function crowdTransforms({ rows, columns, x, z, spacing }: DirectorCrowd) {
  return Array.from({ length: rows * columns }, (_, i) => new Matrix4().makeTranslation(
    x + (i % columns - (columns - 1) / 2) * spacing, 0, z - Math.floor(i / columns) * spacing,
  ));
}

export function Crowd({ settings }: { settings: DirectorCrowd }) {
  const bodies = useRef<InstancedMesh>(null);
  const heads = useRef<InstancedMesh>(null);
  const count = settings.rows * settings.columns;
  useLayoutEffect(() => {
    const matrices = crowdTransforms(settings);
    for (const mesh of [bodies.current, heads.current]) {
      if (!mesh) continue;
      matrices.forEach((matrix, index) => mesh.setMatrixAt(index, matrix));
      mesh.instanceMatrix.needsUpdate = true;
      mesh.computeBoundingSphere();
    }
  }, [settings]);
  return (
    <group>
      <instancedMesh ref={bodies} args={[undefined, undefined, count]} position-y={0.71}>
        <capsuleGeometry args={[0.22, 0.98, 3, 8]} />
        <meshStandardMaterial color={0x687586} />
      </instancedMesh>
      <instancedMesh ref={heads} args={[undefined, undefined, count]} position-y={1.54}>
        <sphereGeometry args={[0.145, 8, 6]} />
        <meshStandardMaterial color={0x99a6b7} />
      </instancedMesh>
    </group>
  );
}
