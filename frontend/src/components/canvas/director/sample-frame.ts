import type { Group } from "three";
import type { DirectorScene } from "@/types/director";

/** Read pixels synchronously, then restore the live scene before async PNG encoding. */
export function withSampleTransforms<T>(sample: DirectorScene, nodes: ReadonlyMap<string, Group>, draw: () => T) {
  const restore: (() => void)[] = [];
  try {
    for (const object of sample.objects) {
      if (object.hidden) continue;
      const node = nodes.get(object.id);
      if (!node) throw new Error(`Missing stage object: ${object.id}`);
      const position = node.position.clone();
      const rotation = node.quaternion.clone();
      restore.push(() => {
        node.position.copy(position);
        node.quaternion.copy(rotation);
        node.updateMatrixWorld(true);
      });
      node.position.fromArray(object.position);
      node.quaternion.fromArray(object.rotation);
    }
    return draw();
  } finally {
    for (const reset of restore) reset();
  }
}
