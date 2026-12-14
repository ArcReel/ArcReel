import type { ComponentProps } from "react";
import { cn } from "cn";
import { StudioErrorBanner } from "@/components/studio/shared/StudioErrorBanner";

/** 旧设置页的行内错误提示保留原来的间距和警告色。 */
export function RequestErrorNotice({ className, ...props }: ComponentProps<typeof StudioErrorBanner>) {
  return <StudioErrorBanner {...props} className={cn("text-warn", className)} />;
}
