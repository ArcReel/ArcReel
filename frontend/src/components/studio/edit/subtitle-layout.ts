import { aspectValue, type PreviewAspect } from "@/utils/preview-aspect";

export interface SubtitleLayout {
  fontSizePercentOfShortSide: number;
  centerFromTopPercent: number;
  maxWidthPercent: number;
}

function round(value: number): number {
  return Math.round(value * 1e6) / 1e6;
}

export function subtitleLayout(aspect: PreviewAspect): SubtitleLayout {
  const portrait = aspectValue(aspect) < 1;
  const emAt1080ShortSide = portrait ? 60 : 40;
  const offset = portrait ? 0.75 : 0.8;
  return {
    fontSizePercentOfShortSide: round((emAt1080ShortSide / 1080) * 100),
    centerFromTopPercent: round(50 + offset * 50),
    maxWidthPercent: portrait ? 82 : 60,
  };
}
