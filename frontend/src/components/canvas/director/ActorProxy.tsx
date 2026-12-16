/* eslint-disable react/no-unknown-property -- 此文件只渲染 React Three Fiber 对象；position、quaternion、args 等是 Three 元素属性，不是 DOM 属性。 */
import { Quaternion, Vector3 } from "three";
import type { DirectorActor } from "@/types/director";
import { poseFrame } from "./rig/pose";
import { ankleHeight, chains, effectors } from "./rig/skeleton";

const up = new Vector3(0, 1, 0);

function Limb({ a, b, radius, color }: {
  a: Vector3; b: Vector3; radius: number; color: string;
}) {
  const axis = b.clone().sub(a);
  const midpoint = a.clone().addScaledVector(axis, 0.5);
  const length = axis.length();
  return (
    <mesh position={midpoint} quaternion={new Quaternion().setFromUnitVectors(up, axis.normalize())}>
      <capsuleGeometry args={[radius, length, 5, 12]} />
      <meshStandardMaterial color={color} />
    </mesh>
  );
}

/** Forward is +Z; the pose pass uses the same grounded skeleton. */
export function ActorProxy({ actor, variant }: { actor: DirectorActor; variant: number }) {
  const { joints, torso, head } = poseFrame(actor);
  const color = actor.proxy;
  return (
    <>
      <group position={joints.pelvis} quaternion={torso}>
        <mesh position={[0, 0.29, 0]} scale={[1, 1, 0.68]}>
          <capsuleGeometry args={[0.21, 0.29, 8, 16]} />
          <meshStandardMaterial color={color} />
        </mesh>
      </group>
      <group position={joints.head} quaternion={head}>
        <mesh scale={[1, 1.17, 1]}>
          {variant % 3 === 0 ? <sphereGeometry args={[0.145, 20, 16]} /> :
            variant % 3 === 1 ? <dodecahedronGeometry args={[0.16]} /> : <boxGeometry args={[0.24, 0.245, 0.24]} />}
          <meshStandardMaterial color={color} />
        </mesh>
        <mesh position={[0, -0.01, 0.155]} rotation={[Math.PI / 2, 0, 0]}>
          <coneGeometry args={[0.042, 0.1, 8]} />
          <meshStandardMaterial color={color} />
        </mesh>
      </group>
      {effectors.map((end) => {
        const { root, hinge, parent } = chains[end];
        const leg = parent === "pelvis";
        return (
          <group key={end}>
            <Limb a={joints[root]} b={joints[hinge]} radius={leg ? 0.092 : 0.066} color={color} />
            <Limb a={joints[hinge]} b={joints[end]} radius={leg ? 0.071 : 0.06} color={color} />
            {leg && (
              <mesh position={joints[end].clone().add(new Vector3(0, 0.055 - ankleHeight, 0.055))}>
                <boxGeometry args={[0.145, 0.11, 0.24]} />
                <meshStandardMaterial color={color} />
              </mesh>
            )}
          </group>
        );
      })}
    </>
  );
}
