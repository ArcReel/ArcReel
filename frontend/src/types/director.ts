import type { AssetType } from "./assets/asset";
import type { DirectorEnvironment } from "./director-environment";
import type { DirectorMotion } from "@/components/canvas/director/motion/tracks";

/** 右手系，Y 向上，单位为米；相机朝局部 −Z。 */
export type DirectorVec3 = [number, number, number];
export type DirectorQuaternion = [number, number, number, number]; // x, y, z, w
export type DirectorPose = "stand" | "sit" | "walk";

export interface DirectorAsset<T extends AssetType = AssetType> {
  type: T;
  /** 角色衍生沿用「本体名/衍生名」，不是片场对象的显示名。 */
  name: string;
}

interface DirectorTransform {
  id: string;
  name?: string | null;
  hidden?: boolean;
  group_id?: string | null;
  position: DirectorVec3;
  rotation: DirectorQuaternion;
  scale: DirectorVec3;
}

export interface DirectorActor extends DirectorTransform {
  kind: "actor";
  asset?: DirectorAsset<"character"> | null;
  proxy: string;
  pose: DirectorPose;
  rig?: Partial<Record<string, DirectorVec3>> | null;
}

export type DirectorPrimitiveKind = "box" | "cylinder" | "plane";
export type DirectorPrimitive = {
  [K in DirectorPrimitiveKind]: DirectorTransform & {
    kind: K;
    asset?: DirectorAsset<"prop" | "scene"> | null;
    proxy?: string | null;
  };
}[DirectorPrimitiveKind];

export type DirectorObject = DirectorActor | DirectorPrimitive;
export type DirectorLookAt =
  | { point: DirectorVec3; object_id?: never }
  | { object_id: string; point?: never };

export interface DirectorCamera {
  id: string;
  name?: string | null;
  position: DirectorVec3;
  look_at: DirectorLookAt;
  vertical_fov: number;
}

/** 与 tests/fixtures/director/two-person.json 共用的草稿内容，不含归属、修订号和编辑器状态。 */
export interface DirectorScene {
  schema_version: 1;
  aspect_ratio: string;
  objects: DirectorObject[];
  cameras: DirectorCamera[];
  active_camera_id: string;
  motion?: DirectorMotion | null;
  environment?: DirectorEnvironment | null;
}
