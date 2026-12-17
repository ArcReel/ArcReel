import type { ReactNode } from "react";
import { Lock } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";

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
