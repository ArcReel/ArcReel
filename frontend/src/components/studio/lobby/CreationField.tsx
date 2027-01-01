import { cn } from "cn";
import type { ReactNode } from "react";
import { Lock } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";

export function choiceClass(selected: boolean): string {
  return cn(
    "relative flex cursor-pointer rounded-lg border transition-colors has-focus-visible:ring-3 has-focus-visible:ring-ring/50",
    selected ? "border-primary/60 bg-primary/10" : "border-border hover:bg-accent",
  );
}

export function CreationField({ title, locked, children }: {
  title: ReactNode;
  locked?: boolean;
  children: ReactNode;
}) {
  const { t } = useTranslation("dashboard");
  return (
    <section className="flex flex-col gap-1.5">
      <div className="flex items-center gap-1">
        <h3 className="text-sm font-medium">{title}</h3>
        {locked && (
          <Tooltip>
            <TooltipTrigger aria-label={t("studio_new_locked")} className="focus-ring grid size-5 place-items-center rounded text-muted-foreground">
              <Lock aria-hidden className="size-3.5" />
            </TooltipTrigger>
            <TooltipContent>{t("studio_new_locked")}</TooltipContent>
          </Tooltip>
        )}
      </div>
      {children}
    </section>
  );
}
