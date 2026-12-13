import type { PreviewAspect } from "@/utils/preview-aspect";

/**
 * 预览字幕的版式，按字幕样式基线（lib/subtitle_style/baseline.py）换算：
 * 竖屏字号 12、行宽 82%、纵向位置 −0.75，横屏字号 8、行宽 60%、纵向位置 −0.8。改动时与基线一并修改。
 */
export interface SubtitleLayout {
  fontSizePercentOfShortSide: number;
  centerFromTopPercent: number;
  maxWidthPercent: number;
}

function round(value: number): number {
  return Math.round(value * 1e6) / 1e6;
}

export function subtitleLayout(aspect: PreviewAspect): SubtitleLayout {
  const portrait = aspect === "9:16";
  const size = portrait ? 12 : 8;
  const offset = portrait ? 0.75 : 0.8;
  return {
    fontSizePercentOfShortSide: round(((size * 5) / 1080) * 100),
    centerFromTopPercent: round(50 + offset * 50),
    maxWidthPercent: portrait ? 82 : 60,
  };
}
