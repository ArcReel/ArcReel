import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Plus, Search } from "lucide-react";
import { SortableHandle, SortableItem, SortableList, type SortableMove } from "@/components/shared/sortable/SortableList";
import { Button } from "@/components/ui/button";
import { InputGroup, InputGroupAddon, InputGroupInput } from "@/components/ui/input-group";
import { resolveUnitStatus } from "./unit-status";
import { UnitStatusBadge } from "./UnitStatusBadge";
import type { ReferenceVideoUnit, UnitStatus } from "@/types";
import { matchesEpisodeItemSearch } from "@/utils/episode-item";

export interface UnitListProps {
  units: ReferenceVideoUnit[];
  selectedId: string | null;
  onSelect: (unitId: string) => void;
  onAdd?: () => void;
  statusMap?: Record<string, UnitStatus>;
  onMove?: (unitId: string, afterId: string | null) => Promise<void>;
  className?: string;
}

export function UnitList({ units, selectedId, onSelect, onAdd, statusMap, onMove, className = "" }: UnitListProps) {
  const { t } = useTranslation("dashboard");
  const [query, setQuery] = useState("");
  const [pendingOrder, setPendingOrder] = useState<string[] | null>(null);

  const byId = useMemo(() => new Map(units.map((u) => [u.unit_id, u])), [units]);
  const ids = pendingOrder ?? units.map((u) => u.unit_id);
  const filtering = query.trim().length > 0;
  const reorderable = Boolean(onMove) && !filtering && pendingOrder === null;

  const positionById = useMemo(() => new Map(ids.map((id, i) => [id, i + 1])), [ids]);
  const positionLabel = (id: string) => t("common:item_position_unit", { position: positionById.get(id) });

  const shown = useMemo(() => {
    const ordered = ids.flatMap((id) => byId.get(id) ?? []);
    if (!filtering) return ordered;
    return ordered.filter((u) =>
      matchesEpisodeItemSearch(query, {
        id: u.unit_id,
        position: positionById.get(u.unit_id),
        text: u.text,
      }),
    );
  }, [ids, byId, filtering, positionById, query]);

  const move = ({ id, to, ids: next }: SortableMove<string>) => {
    if (!onMove) return;
    setPendingOrder(next);
    void onMove(id, to > 0 ? next[to - 1] : null).finally(() => setPendingOrder(null));
  };

  return (
    <div className={`flex min-h-0 flex-col border-r border-border ${className}`}>
      <div className="flex items-center gap-2 px-3 pt-3 pb-2">
        <h2 className="text-xs font-medium text-muted-foreground">{t("reference_unit_list_title")}</h2>
        <span className="font-mono text-xs tabular-nums text-muted-foreground">{units.length}</span>
        <span className="flex-1" />
        <Button variant="ghost" size="xs" disabled={!onAdd} onClick={onAdd}>
          <Plus aria-hidden data-icon="inline-start" />
          {t("reference_unit_new")}
        </Button>
      </div>

      <div className="px-3 pb-2">
        <InputGroup>
          <InputGroupAddon>
            <Search aria-hidden />
          </InputGroupAddon>
          <InputGroupInput
            type="search"
            autoComplete="off"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={t("reference_unit_search_placeholder")}
            aria-label={t("reference_unit_search_placeholder")}
          />
        </InputGroup>
      </div>

      {units.length === 0 ? (
        <p className="flex flex-1 items-center justify-center p-6 text-sm text-muted-foreground">
          {t("reference_canvas_empty")}
        </p>
      ) : shown.length === 0 ? (
        <p className="flex flex-1 items-center justify-center px-2 py-6 text-center text-xs text-muted-foreground">
          {t("reference_unit_search_empty")}
        </p>
      ) : (
        <SortableList
          ids={ids}
          disabled={!reorderable}
          getName={positionLabel}
          onMove={move}
        >
          <ul aria-label={t("reference_unit_list_title")} className="relative min-h-0 flex-1 overflow-y-auto px-2 pb-2">
            {shown.map((u) => {
              const selected = u.unit_id === selectedId;
              return (
                <SortableItem
                  key={u.unit_id}
                  id={u.unit_id}
                  className="group/unit mb-1 flex items-start gap-0.5 rounded-lg bg-background data-dragging:shadow-overlay"
                >
                  {onMove && (
                    <span className="pt-1.5">
                      <SortableHandle label={t("reference_unit_reorder", { id: positionLabel(u.unit_id) })} />
                    </span>
                  )}
                  <button
                    type="button"
                    data-reference-unit={u.unit_id}
                    data-testid={`unit-row-${u.unit_id}`}
                    aria-current={selected || undefined}
                    onClick={() => onSelect(u.unit_id)}
                    className={`focus-ring flex min-w-0 flex-1 flex-col gap-1.5 rounded-lg border p-2.5 text-left transition-colors duration-fast ${
                      selected ? "border-primary/30 bg-primary/10" : "border-transparent hover:bg-muted/50"
                    }`}
                  >
                    <span translate="no" className="num text-xs font-semibold wrap-anywhere text-foreground">
                      {u.unit_id}
                    </span>
                    {u.text ? (
                      <span
                        className={`line-clamp-2 text-xs leading-snug ${
                          selected ? "text-foreground" : "text-subtle-foreground"
                        }`}
                      >
                        {u.text}
                      </span>
                    ) : null}
                    <span className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                      <UnitStatusBadge status={resolveUnitStatus(u, statusMap)} />
                      <span className="num">
                        {u.duration_seconds == null ? t("script_untimed") : t("reference_editor_unit_meta", { duration: u.duration_seconds })}
                      </span>
                      {u.pending_authoring === true && (
                        <span className="rounded-sm bg-warn/15 px-1.5 py-0.5 text-xs font-medium text-warn">
                          {t("prompt_authoring_entry_pending")}
                        </span>
                      )}
                    </span>
                  </button>
                </SortableItem>
              );
            })}
          </ul>
        </SortableList>
      )}
    </div>
  );
}
