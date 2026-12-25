import { Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";

export function LoadingState({ variant }: { variant: "screen" | "pane" }) {
  const { t } = useTranslation("common");
  return (
    <div
      role="status"
      aria-live="polite"
      className={
        variant === "screen"
          ? "flex h-dvh items-center justify-center bg-background text-sm text-muted-foreground"
          : "flex h-full items-center justify-center text-sm text-muted-foreground"
      }
    >
      <span className="sg-skeleton-delayed inline-flex items-center gap-2">
        <Loader2 aria-hidden className="size-4 motion-safe:animate-spin" />
        {t("loading")}
      </span>
    </div>
  );
}
