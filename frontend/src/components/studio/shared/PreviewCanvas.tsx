import type { ComponentProps } from "react";
import { cn } from "cn";

/** 骨架与成片预览共用不透明底色和画幅，切换时始终盖住下层面板。 */
export function PreviewCanvas({ portrait, ...props }: Omit<ComponentProps<"div">, "className"> & { portrait: boolean }) {
  return <div {...props} className={cn(
    "@container-size relative overflow-hidden rounded-lg surface-media",
    portrait ? "aspect-[9/16] w-[min(100cqw,calc(100cqh*9/16))]" : "aspect-video w-[min(100cqw,calc(100cqh*16/9))]",
  )} />;
}
