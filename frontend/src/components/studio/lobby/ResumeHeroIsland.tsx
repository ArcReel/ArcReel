import { buttonVariants } from "@/components/ui/button";
import { ArrowRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import { LobbyProjectCard, type LobbyProjectCardProps } from "./LobbyProjectCard";
import { readLastWorkbench } from "../studio-store";
import { parseStudioLocation } from "../studio-location";

export function ResumeHeroIsland(props: LobbyProjectCardProps) {
  const { t } = useTranslation("dashboard");
  const saved = readLastWorkbench(props.project.name) ?? props.href;
  const [path, query] = saved.split("?");
  const target = parseStudioLocation(path, query ?? "");
  const order = props.project.status.pipeline?.episode_order ?? [];
  const position = target?.episode ? order.indexOf(target.episode) + 1 : 0;
  const href = target?.episode && !position ? props.href : saved;
  const stage = target?.view === "assets" ? t("studio_assets") : target?.view === "source" ? t("studio_source")
    : target && position ? `${t("common:episode_position_name", { position })} · ${t(`studio_stage_${target.stage}`)}` : null;
  return <LobbyProjectCard {...props} href={href} resume={
    <span className={buttonVariants({ size: "lg", className: "ml-auto max-w-full max-sm:min-h-[44px] max-sm:w-full" })}>
      <span className="truncate">{t("lobby_resume")}{stage && ` · ${stage}`}</span>
      <ArrowRight aria-hidden data-icon="inline-end" />
    </span>
  } />;
}
