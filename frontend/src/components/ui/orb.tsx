import { Sparkles } from "lucide-react";

export function BrandOrb({ busy = false, size = "md" }: { busy?: boolean; size?: "sm" | "md" }) {
  return (
    <span aria-hidden data-busy={busy || undefined}
      className={size === "sm" ? "sg-orb size-[1.285rem]" : "sg-orb size-[1.714rem]"}>
      <Sparkles className="size-[55%]" />
    </span>
  );
}
