import { memo, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Check, ListFilter } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { SIZES, type useStripSize } from "./strip-size";
import { isFiltered, matchesShot, SHOT_FILTERS, useShotsView, type EpisodeScriptRead, type ShotFilter } from "./episode-shots";

export const ShotFilterControls = memo(function ShotFilterControls({
  read,
  density,
}: {
  read: EpisodeScriptRead;
  density?: ReturnType<typeof useStripSize>;
}) {
  const { t } = useTranslation("dashboard");
  const [open, setOpen] = useState(false);
  const [view, update] = useShotsView();
  const filters = useMemo(
    () => SHOT_FILTERS.filter((key) => read.kind !== "video_units" || key !== "no_image"),
    [read.kind],
  );
  const counts = useMemo(() => {
    const map: Record<ShotFilter, number> = {
      all: 0,
      attention: 0,
      no_image: 0,
      no_video: 0,
      draft_video: 0,
      has_video: 0,
    };
    const query = view.query;
    for (const shot of read.shots) {
      if (!matchesShot(shot, { filter: "all", query })) continue;
      map.all += 1;
      const missingImage = !shot.image || shot.status?.storyboard_status === "missing";
      const missingVideo = !shot.video || shot.status?.video_status === "missing";
      if (
        shot.task?.status === "failed" ||
        shot.status?.storyboard_status === "stale" ||
        (shot.reference ? missingVideo : missingImage)
      ) {
        map.attention += 1;
      }
      if (missingImage) map.no_image += 1;
      if (missingVideo) map.no_video += 1;
      else map.has_video += 1;
      if (shot.status?.current_video_role === "draft") map.draft_video += 1;
    }
    return map;
  }, [read.shots, view.query]);

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger render={<Button size="sm" variant="ghost" className="rounded-full" aria-label={t("shots_filter")} />}>
        <ListFilter />{counts[view.filter]} {view.filter === "all" ? t("shots_unit") : t(`shots_filter_${view.filter}`)}
        {!isFiltered(view) && counts.attention > 0 && <span className="size-1.5 rounded-full bg-warn" />}
      </PopoverTrigger>
      <PopoverContent align="start" className="glass-surface overflow-hidden rounded-2xl p-0">
        <div className="space-y-2 overflow-y-auto p-2.5">
          <Input data-testid="shot-filter-query" type="search" value={view.query} aria-label={t("shots_filter_query")}
            placeholder={t("shots_filter_query")} onChange={(e) => update({ query: e.target.value, picked: [] })} />
          <div>{filters.map((filter) => (
            <Button key={filter} size="sm" className="w-full justify-start" variant={view.filter === filter ? "secondary" : "ghost"}
              aria-pressed={view.filter === filter} onClick={() => { update({ filter, picked: [] }); setOpen(false); }}>
              {t(`shots_filter_${filter}`)}{view.filter === filter && <Check />}
              <span className="ml-auto tabular-nums">{counts[filter]}</span>
            </Button>
          ))}</div>
          {density && <div className="space-y-1 border-t pt-2">
            <p className="text-xs text-muted-foreground">{t("shots_strip_size")}</p>
            <SegmentedControl label={t("shots_strip_size")} className="shot-seg" value={density.size} onChange={density.setSize}
              options={SIZES.map((value) => ({ value, label: t(`shots_strip_${value}`) }))} />
          </div>}
          {!!view.picked.length && <p className="text-xs text-warn">{t("shots_filter_clears", { count: view.picked.length })}</p>}
        </div>
      </PopoverContent>
    </Popover>
  );
});
