import { memo, useDeferredValue, useMemo } from "react";
import { useTranslation } from "react-i18next";
import type { AssetSheetType } from "@/types";
import { useAssetSheetStatus } from "@/components/studio/assets/model/useAssetSheetStatus";
import { splitDerivativeReference } from "@/utils/reference-mentions";
import { InspectorSkeleton } from "../shared/StudioSkeleton";
import { useStudio } from "../studio-context";
import { cachedReferences } from "./refCache";
import { useScript } from "./useScriptManuscript";

interface PacingEntry {
  id: string;
  seconds: number | null | undefined;
  overflow: boolean;
}

interface CastEntry {
  type: AssetSheetType;
  name: string;
  count: number;
}

interface PacingSummary {
  items: PacingEntry[];
  totalDuration: number;
  maxDuration: number;
  hasUntimed: boolean;
  hasOverflow: boolean;
}

function pacingEqual(a: PacingSummary, b: PacingSummary) {
  return (
    a.totalDuration === b.totalDuration &&
    a.maxDuration === b.maxDuration &&
    a.hasUntimed === b.hasUntimed &&
    a.hasOverflow === b.hasOverflow &&
    a.items.length === b.items.length &&
    a.items.every((p, i) => p.id === b.items[i].id && p.seconds === b.items[i].seconds && p.overflow === b.items[i].overflow)
  );
}

function castEqual(a: CastEntry[], b: CastEntry[]) {
  return (
    a.length === b.length &&
    a.every((item, i) => item.type === b[i].type && item.name === b[i].name && item.count === b[i].count)
  );
}

const PacingSection = memo(function PacingSection({
  pacing,
  active,
  focusShot,
}: {
  pacing: PacingSummary;
  active?: string;
  focusShot: (id: string) => void;
}) {
  const { t } = useTranslation("dashboard");
  const { items, totalDuration, maxDuration, hasUntimed, hasOverflow } = pacing;
  const compact = items.length <= 8;
  return (
    <section>
      <h3 className="font-semibold">{t("script_pacing")}</h3>
      <p className="mt-1 text-xs text-muted-foreground tabular-nums">
        {t("studio_shots_count", { count: items.length })} · {t("script_total", { count: totalDuration })}
      </p>
      <div className="sb-chart">
        {items.map(({ id, seconds, overflow }) => {
          const label = [
            id === "new" ? t("script_add") : id === "split" ? t("script_part", { number: 2 }) : id,
            seconds ? seconds + "s" : t("script_untimed"),
            overflow && t("script_overflow"),
          ].filter(Boolean).join(" · ");
          return (
            <button key={id} type="button" aria-label={label} title={label} aria-pressed={active === id}
              data-tone={overflow ? "overflow" : !seconds ? "untimed" : "timed"} onClick={() => focusShot(id)}>
              <i style={{ height: (seconds ? 12 + (compact ? 62 : 80) * seconds / maxDuration : 12) + "%" }}>
                {compact && <span>{seconds ? seconds + "s" : "—"}</span>}
              </i>
            </button>
          );
        })}
      </div>
      <p className="flex flex-wrap gap-2 text-xs text-muted-foreground">
        {hasUntimed && <span>○ {t("script_untimed")}</span>}
        {hasOverflow && <span className="text-warn">● {t("script_overflow")}</span>}
      </p>
    </section>
  );
}, (prev, next) =>
  prev.active === next.active &&
  prev.focusShot === next.focusShot &&
  pacingEqual(prev.pacing, next.pacing),
);

const CastSection = memo(function CastSection({
  cast,
  sheetMap,
  loaded,
}: {
  cast: CastEntry[];
  sheetMap: Map<string, string>;
  loaded: boolean;
}) {
  const { t } = useTranslation("dashboard");
  const { openFocus } = useStudio();
  return (
    <section className="border-t pt-3">
      <h3 className="mb-2 font-semibold">{t("script_cast")}</h3>
      {!cast.length && <p className="text-xs text-muted-foreground">{t("script_no_cast")}</p>}
      {cast.map(({ name, type, count }) => {
        const [owner, derivative] = splitDerivativeReference(name);
        const status = sheetMap.get(`${type}\0${owner}\0${derivative}`);
        return (
          <button className="flex w-full cursor-pointer items-center gap-2 rounded-lg px-1 py-2 text-left hover:bg-muted"
            key={type + name} onClick={() => openFocus({ kind: "asset", asset_type: type, asset_id: name })}>
            <span className="min-w-0 flex-1 truncate">@{name}</span>
            <span className="font-mono text-xs text-muted-foreground">×{count}</span>
            {loaded && (
              <span className="rounded-md bg-muted px-1.5 py-1 text-xs text-muted-foreground">
                {status ? t(`script_sheet_${status}`) : t("script_sheet_missing")}
              </span>
            )}
          </button>
        );
      })}
    </section>
  );
}, (prev, next) =>
  prev.loaded === next.loaded &&
  prev.sheetMap === next.sheetMap &&
  castEqual(prev.cast, next.cast),
);

export function ScriptOutlineTitle() {
  const { t } = useTranslation("dashboard");
  return <h2 className="flex-1 text-sm font-semibold">{t("script_outline")}</h2>;
}

export function ScriptOutlineInspector() {
  const { t } = useTranslation("dashboard");
  const { read, cards: rawCards, active: rawActive, focusShot, timings: rawTimings, kind, paragraphs, locate, view, lookup } = useScript();
  const cards = useDeferredValue(rawCards);
  const timings = useDeferredValue(rawTimings);
  const active = useDeferredValue(rawActive);
  const { location } = useStudio();

  const cast = useMemo(() => {
    const all = new Map<string, CastEntry>();
    for (const { row } of cards) {
      for (const ref of cachedReferences(row, kind, lookup)) {
        const key = ref.type + "/" + ref.name;
        const existing = all.get(key);
        if (existing) existing.count += 1;
        else all.set(key, { type: ref.type, name: ref.name, count: 1 });
      }
    }
    return [...all.values()].sort((a, b) => b.count - a.count);
  }, [cards, kind, lookup]);

  const pacing = useMemo<PacingSummary>(() => {
    let totalDuration = 0;
    let maxDuration = 1;
    let hasUntimed = false;
    let hasOverflow = false;
    const items = new Array<PacingEntry>(cards.length);
    for (let i = 0; i < cards.length; i++) {
      const { row, id } = cards[i];
      const seconds = row.duration_seconds;
      const overflow = !!seconds && timings[id] > seconds;
      if (seconds) {
        totalDuration += seconds;
        if (seconds > maxDuration) maxDuration = seconds;
      } else {
        hasUntimed = true;
      }
      if (overflow) hasOverflow = true;
      items[i] = { id, seconds, overflow };
    }
    return { items, totalDuration, maxDuration, hasUntimed, hasOverflow };
  }, [cards, timings]);

  const { rows: sheets, loaded } = useAssetSheetStatus(location.project, !!cast.length);
  const sheetMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const s of sheets) {
      const key = `${s.asset_type}\0${s.name}\0${s.derivative ?? ""}`;
      if (!map.has(key)) map.set(key, s.status);
    }
    return map;
  }, [sheets]);

  const unlinkedInfo = useMemo(() => {
    let first = -1;
    let count = 0;
    for (let i = 0; i < paragraphs.length; i++) {
      if (!paragraphs[i].shots.length) {
        if (first < 0) first = i;
        count++;
      }
    }
    return { first, count };
  }, [paragraphs]);

  if (read.status === "loading" && !cards.length) return <InspectorSkeleton />;
  const unlinked = view === "compare" ? unlinkedInfo.first : -1;
  return (
    <div className="space-y-5 text-sm">
      <PacingSection pacing={pacing} active={active} focusShot={focusShot} />
      <CastSection cast={cast} sheetMap={sheetMap} loaded={loaded} />
      {unlinked >= 0 && (
        <button className="text-xs text-muted-foreground hover:underline" onClick={() => locate(unlinked)}>
          {t("source_unlinked")} · {unlinkedInfo.count}
        </button>
      )}
    </div>
  );
}
