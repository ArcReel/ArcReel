import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { ChevronLeft } from "lucide-react";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { useReturnTo } from "@/components/shared/page-shell/return-to";
import { Button } from "@/components/ui/button";

export function AssetLibraryHeader({ children }: { children: ReactNode }) {
  const { t } = useTranslation(["assets", "common"]);
  const goBack = useReturnTo();
  return (
    <header className="flex h-14 shrink-0 items-center gap-3 border-b border-border pr-6 pl-3 xl:pr-8">
      <div className="flex min-w-0 flex-1 items-center gap-3">
        <Button variant="ghost" onClick={goBack}>
          <ChevronLeft aria-hidden data-icon="inline-start" />
          {t("common:back")}
        </Button>
        <span aria-hidden className="h-4 w-px shrink-0 bg-border" />
        <h1 className="min-w-0 text-base font-medium">
          <TruncatedText text={t("library_title")} />
        </h1>
        <TruncatedText text={t("library_subtitle")} className="text-sm text-muted-foreground" />
      </div>
      <div className="flex shrink-0 items-center gap-2">{children}</div>
    </header>
  );
}
