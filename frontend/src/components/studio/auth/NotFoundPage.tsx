import { DesktopDragStrip } from "@/desktop/DesktopWindowBridge";
import { Link } from "wouter";
import { useTranslation } from "react-i18next";
import { ROUTE_APP_STUDIO } from "@/app-routes";
import { buttonVariants } from "@/components/ui/button";

export function NotFoundPage() {
  const { t } = useTranslation("common");

  return (
    <main className="surface-canvas flex h-dvh overflow-y-auto p-4">
      <DesktopDragStrip />
      <div className="surface-island m-auto flex w-full max-w-md flex-col items-center gap-3 p-8 text-center">
        <p aria-hidden className="font-editorial text-9xl leading-none tracking-tighter text-primary">
          404
        </p>
        <h1 className="text-lg font-medium">{t("not_found_title")}</h1>
        <p className="text-sm text-muted-foreground">{t("not_found_description")}</p>
        <Link href={`~${ROUTE_APP_STUDIO}`} replace className={buttonVariants({ className: "mt-4 rounded-full" })}>
          {t("not_found_back")}
        </Link>
      </div>
    </main>
  );
}
