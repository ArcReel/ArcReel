import { useEffect, useId, useState } from "react";
import { AlertTriangle, BadgeCheck } from "lucide-react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { reportNonAbortError } from "@/utils/async";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { MarketEntry, MarketEntryAggregate, MarketSourceKind } from "@/types";
import { SkillIconBadge } from "../../shared/skills/skill-icons";
import { MarketEntryStats } from "./MarketEntryStats";
import { MarketInstallBadges } from "./MarketInstallBadges";

function useEntryIconUrl(entry: MarketEntry): string | null {
  const [url, setUrl] = useState<string | null>(null);
  const { source_id: sourceId, slug, version, icon } = entry;

  useEffect(() => {
    if (!icon) return;
    const controller = new AbortController();
    let objectUrl: string | null = null;
    API.getMarketEntryIcon(sourceId, slug, version, { signal: controller.signal })
      .then((blob) => {
        if (controller.signal.aborted) return;
        objectUrl = URL.createObjectURL(blob);
        setUrl(objectUrl);
      })
      .catch((err: unknown) => {
        reportNonAbortError("market-entry-card:icon", err, controller.signal);
      });
    return () => {
      controller.abort();
      if (objectUrl !== null) URL.revokeObjectURL(objectUrl);
      setUrl(null);
    };
  }, [icon, slug, sourceId, version]);

  return url;
}

export function EntryIcon({ entry }: { entry: MarketEntry }) {
  const url = useEntryIconUrl(entry);
  if (url !== null) {
    return <img src={url} alt="" width={44} height={44}
      className="size-11 shrink-0 rounded-xl bg-muted/40 object-contain p-1 ring-1 ring-border/60 ring-inset" />;
  }
  if (entry.type === "skill") return <SkillIconBadge name={entry.slug} icon={entry.icon_name} size="md" />;
  return (
    <span aria-hidden className="grid size-11 shrink-0 place-items-center rounded-xl bg-primary/8 text-lg font-semibold text-primary ring-1 ring-primary/15 ring-inset">
      {entry.name.trim().charAt(0).toUpperCase()}
    </span>
  );
}

export function SkillCommand({ entry }: { entry: MarketEntry }) {
  return entry.type === "skill" && entry.user_invocable
    ? <span className="max-w-full truncate rounded-md bg-muted px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">/{entry.slug}</span>
    : null;
}

export function SourceChip({ name, kind }: { name: string; kind: MarketSourceKind | null }) {
  const { t } = useTranslation("dashboard");
  return (
    <span className="relative inline-flex min-w-0 items-center gap-1 text-xs text-muted-foreground">
      {kind === "official" && (
        <BadgeCheck className="size-3.5 shrink-0 text-primary" role="img" aria-label={t("market_source_official")} />
      )}
      <TruncatedText text={name} />
    </span>
  );
}

export function MarketEntryCard({
  entry,
  sourceName,
  sourceKind,
  aggregate = null,
  onOpen,
  onInstalledOpen,
}: {
  entry: MarketEntry;
  sourceName: string;
  sourceKind: MarketSourceKind | null;
  aggregate?: MarketEntryAggregate | null;
  onOpen: () => void;
  onInstalledOpen: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const titleId = useId();
  const unmet = !entry.min_app_version_satisfied && entry.min_app_version !== null;
  const { installation } = entry;
  const skill = entry.type === "skill";
  const current = installation?.state === "current";
  const media = entry.media_type === "image" || entry.media_type === "video" ? entry.media_type : null;

  return (
    <article
      aria-labelledby={titleId}
      className="sg-card-interactive relative flex min-w-0 flex-col gap-3 surface-raised ring-1 ring-border/60 p-4 hover:ring-border"
    >
      <div className="flex min-w-0 items-start gap-3">
        <EntryIcon entry={entry} />
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <h3 id={titleId} className="min-w-0 text-[15px] leading-snug font-semibold tracking-tight wrap-anywhere">
              <button
                type="button"
                onClick={onOpen}
                className="line-clamp-2 text-left outline-none after:absolute after:inset-0 after:rounded-[inherit] focus-visible:after:ring-3 focus-visible:after:ring-ring/50"
              >
                {entry.title || entry.name}
              </button>
            </h3>
            <SkillCommand entry={entry} />
          </div>
          <TruncatedText
            text={t("market_entry_byline", { author: entry.author, version: entry.version })}
            className="text-xs text-muted-foreground"
            focusable={false}
          />
        </div>
      </div>
      {entry.description && <p className="line-clamp-2 text-[13px] leading-relaxed wrap-anywhere text-muted-foreground">{entry.description}</p>}
      {(entry.installed_anywhere || media || installation || unmet) && (
        <div className="flex flex-wrap items-center gap-1">
          {media && <Badge variant="secondary">{t(media === "image" ? "media_type_image" : "media_type_video")}</Badge>}
          {(installation || entry.installed_anywhere) && <MarketInstallBadges state={installation?.state}
            modified={!!installation?.modified} global={entry.installed_global} project={entry.installed_project} />}
          {unmet && (
            <Badge variant="outline">
              <AlertTriangle data-icon="inline-start" className="text-warn" aria-hidden />
              {t("market_requires_app", { version: entry.min_app_version })}
            </Badge>
          )}
        </div>
      )}
      <div className="mt-auto flex min-w-0 items-center gap-3 border-t border-border/60 pt-3">
        <div className="flex min-w-0 flex-1 items-center gap-3">
          <SourceChip name={sourceName} kind={sourceKind} />
          {aggregate && <MarketEntryStats aggregate={aggregate} />}
        </div>
        <Button
          variant={current ? "ghost" : "outline"}
          size="sm"
          disabled={unmet && !current}
          onClick={current && !skill ? onInstalledOpen : onOpen}
          className="relative shrink-0"
        >
          {t(current ? (skill ? "market_skill_preview" : "market_open_endpoint") : installation ? "market_update" : "market_install")}
        </Button>
      </div>
    </article>
  );
}
