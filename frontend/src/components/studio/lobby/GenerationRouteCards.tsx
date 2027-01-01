import { useId } from "react";
import { Clapperboard, Images } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import type { GenerationRoute } from "@/utils/generation-mode";
import { ROUTE_META } from "../settings/model/generation-route-meta";
import { choiceClass, CreationField } from "./CreationField";

const ROUTES = [
  { route: "storyboard", Icon: Clapperboard },
  { route: "reference_video", Icon: Images },
] as const;

export function GenerationRouteCards({ value, onChange }: {
  value: GenerationRoute;
  onChange: (next: GenerationRoute) => void;
}) {
  const { t } = useTranslation("dashboard");
  const labelId = useId();
  return (
    <CreationField title={<span id={labelId}>{t("generation_route")}</span>} locked>
      <div role="radiogroup" aria-labelledby={labelId} aria-required="true" className="grid gap-2 @md:grid-cols-2">
        {ROUTES.map(({ route, Icon }) => {
          const selected = value === route;
          const meta = ROUTE_META[route];
          return (
            <label
              key={route}
              className={cn(choiceClass(selected), "items-center gap-3 px-3 py-2")}
            >
              <input type="radio" name={labelId} value={route} checked={selected}
                onChange={() => onChange(route)} className="sr-only" />
              <Icon aria-hidden className={cn("size-5 shrink-0", selected ? "text-primary" : "text-muted-foreground")} />
              <span className="flex min-w-0 flex-col gap-0.5">
                <span className="text-sm font-medium">{t(meta.nameKey)}</span>
                <span className={cn("text-xs", selected ? "text-subtle-foreground" : "text-muted-foreground")}>
                  {t(meta.descKey)}
                </span>
              </span>
            </label>
          );
        })}
      </div>
    </CreationField>
  );
}
