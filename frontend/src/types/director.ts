import type { AssetType } from "./assets/asset";
import type { DirectorEnvironment } from "./director-environment";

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

export type DirectorInterpolation = "linear" | "ease" | "step";
export interface DirectorTrackValues {
  position: DirectorVec3;
  rotation: DirectorQuaternion;
  look_at: DirectorVec3;
  vertical_fov: number;
}
export type DirectorTrack<P extends keyof DirectorTrackValues = keyof DirectorTrackValues> = {
  [K in P]: {
    target_id: string;
    property: K;
    interpolation: DirectorInterpolation;
    keyframes: { time_ms: number; value: DirectorTrackValues[K] }[];
  };
}[P];

export interface DirectorFollow {
  target_id: string;
  subject_id: string;
  start_ms: number;
  end_ms: number;
  distance: number;
  height: number;
  angle_deg: number;
  focus_height: number;
}

export interface DirectorMotion {
  schema_version: 1;
  duration_ms: number;
  tracks: DirectorTrack[];
  follows: DirectorFollow[];
  markers: number[];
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
