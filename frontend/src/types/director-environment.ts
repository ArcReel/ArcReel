/** 与 lib/director/environment.py 一致。仅允许项目导入库的内容地址。 */
export interface DirectorEnvironment {
  model?: string | null;
  scale?: number;
  panorama?: string | null;
  /** 等距柱状背景绕 Y 轴旋转，单位为度。 */
  rotation?: number;
  brightness?: number;
  light?: number;
  crowd?: DirectorCrowd | null;
}

export interface DirectorCrowd {
  rows: number;
  columns: number;
  spacing: number;
  x: number;
  z: number;
}
