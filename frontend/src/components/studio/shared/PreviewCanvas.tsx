import type { ComponentProps } from "react";
import { cn } from "cn";

/** 骨架与成片预览共用画幅，移动端首帧就绪前沿用主题底色。 */
export function PreviewCanvas({ portrait, loading, ...props }: Omit<ComponentProps<"div">, "className"> & { portrait: boolean; loading?: boolean }) {
  return <div {...props} className={cn(
    "@container-size relative overflow-hidden rounded-lg",
    loading ? "max-md:bg-muted/60 md:surface-media" : "surface-media",
    portrait ? "aspect-[9/16] w-[min(100cqw,calc(100cqh*9/16))]" : "aspect-video w-[min(100cqw,calc(100cqh*16/9))]",
  )} />;
}
