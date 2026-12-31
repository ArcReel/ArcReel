import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { DetailPane } from "../shared/DetailPane";
import { ProviderDetailSkeleton } from "../shared/StudioSkeleton";

export function ProviderDetailFallback({ error, onRetry }: { error: string | null; onRetry: () => void }) {
  const { t } = useTranslation("common");
  return (
    <DetailPane>
      {error ? (
        <div role="alert" className="flex flex-col items-start gap-3 p-6">
          <p className="text-sm font-medium text-warn">{t("load_failed")}</p>
          <p className="text-sm text-subtle-foreground">{error}</p>
          <Button variant="outline" size="sm" onClick={onRetry}>{t("retry")}</Button>
        </div>
      ) : (
        <ProviderDetailSkeleton />
      )}
    </DetailPane>
  );
}
