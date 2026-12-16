import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import type { EpisodeScriptRead } from "./shots/episode-shots";

export function ScriptStatus({ status, shots, retry }: Pick<EpisodeScriptRead, "status" | "shots" | "retry">) {
  const { t } = useTranslation("dashboard");
  if (status === "error") {
    return (
      <div className="flex items-center gap-2">
        <span role="alert" className="text-sm text-destructive">{t("studio_script_load_failed")}</span>
        <Button variant="outline" size="sm" onClick={retry}>{t("common:retry")}</Button>
      </div>
    );
  }
  if (status === "loading") return <p className="text-sm text-muted-foreground">{t("studio_script_loading")}</p>;
  if (status === "missing") return <p className="text-sm text-muted-foreground">{t("studio_script_missing")}</p>;
  return <p className="shrink-0 text-sm text-muted-foreground tabular-nums">{t("studio_shots_count", { count: shots.length })}</p>;
}
