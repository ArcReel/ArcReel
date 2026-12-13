import { useTranslation } from "react-i18next";
import { Search } from "lucide-react";
import { InputGroup, InputGroupAddon, InputGroupInput } from "@/components/ui/input-group";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { isFiltered, SHOT_FILTERS, useShotsView, type ShotFilter } from "./episode-shots";

/** 胶片条与全集网格共用的筛选：两处读写同一份视图状态。 */
export function ShotFilterControls({ total, shown, reference }: { total: number; shown: number; reference: boolean }) {
  const { t } = useTranslation("dashboard");
  const [view, updateView] = useShotsView();
  // 切换筛选会清空勾选：勾选期间先预告，切换时立即清空。
  const filters = SHOT_FILTERS.filter((value) => !reference || value !== "no_image");
  const change = (patch: Partial<typeof view>) => updateView({ ...patch, picked: [] });
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2">
      <InputGroup className="h-7 w-auto max-w-64 min-w-40 flex-1">
        <InputGroupInput data-testid="shot-filter-query" type="search" className="text-xs" value={view.query}
          aria-label={t("shots_filter_query")} placeholder={t("shots_filter_query")}
          onChange={(event) => change({ query: event.target.value })} />
        <InputGroupAddon>
          <Search aria-hidden />
        </InputGroupAddon>
      </InputGroup>
      <Select<ShotFilter> value={view.filter} onValueChange={(next) => next && change({ filter: next })}
        items={filters.map((value) => ({ value, label: t(`shots_filter_${value}`) }))}>
        <SelectTrigger size="sm" aria-label={t("shots_filter")} className="w-auto max-w-40"><SelectValue /></SelectTrigger>
        <SelectContent>
          {filters.map((value) => <SelectItem key={value} value={value}>{t(`shots_filter_${value}`)}</SelectItem>)}
        </SelectContent>
      </Select>
      {isFiltered(view) && <span className="text-xs text-muted-foreground tabular-nums">{t("shots_filter_count", { shown, total })}</span>}
      {view.picked.length > 0 && <span className="text-xs text-muted-foreground">{t("shots_filter_clears", { count: view.picked.length })}</span>}
    </div>
  );
}
