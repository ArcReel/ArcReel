import { useMemo } from "react";
import { History } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { useAssetSheetStatus } from "@/components/canvas/lorebook/useAssetSheetStatus";
import { buildMentionLookup, splitDerivativeReference } from "@/utils/reference-mentions";
import { useStudio, useStudioProject } from "../studio-context";
import { references } from "./manuscript";
import { useScript } from "./useScriptManuscript";

export function ScriptOutlineTitle() {
  const { t } = useTranslation("dashboard");
  return <h2 className="flex-1 text-sm font-semibold">{t("script_outline")}</h2>;
}

export function ScriptOutlineInspector() {
  const { t } = useTranslation("dashboard");
  const { cards, active, focusShot, timings, kind, source, paragraphs, locate, revision, setHistory,
    draft, sourceDirty, busy, running, setNotice, view } = useScript();
  const { location, openFocus } = useStudio();
  const project = useStudioProject();
  const lookup = useMemo(() => buildMentionLookup(project), [project]);
  const cast = useMemo(() => {
    const all = new Map<string, ReturnType<typeof references>[number] & { count: number }>();
    for (const { row } of cards) for (const ref of references(row, kind, lookup)) {
      const key = ref.type + "/" + ref.name;
      all.set(key, { ...ref, count: (all.get(key)?.count ?? 0) + 1 });
    }
    return [...all.values()].sort((a,b) => b.count - a.count);
  }, [cards, kind, lookup]);
  const sheets = useAssetSheetStatus(location.project, !!cast.length);
  const max = Math.max(1, ...cards.map(({ row }) => row.duration_seconds ?? 0));
  const reason = !revision ? t("studio_script_missing") : draft || sourceDirty ? t("shot_detail_save_first") :
    running ? t("writing_active") : "";
  return <div className="space-y-5 text-sm">
    <section>
      <h3 className="font-semibold">{t("script_pacing")}</h3>
      <p className="mt-1 text-xs text-muted-foreground tabular-nums">
        {t("studio_shots_count", { count: cards.length })} · {t("script_total", { count: cards.reduce((sum, c) => sum + (c.row.duration_seconds ?? 0), 0) })}
      </p>
      <div className="sb-chart">
        {cards.map(({ row, id }) => {
          const seconds = row.duration_seconds;
          const overflow = !!seconds && timings[id] > seconds;
          const label = [id === "new" ? t("script_add") : id === "split" ? t("script_part", { number: 2 }) : id,
            seconds ? seconds + "s" : t("script_untimed"), overflow && t("script_overflow")].filter(Boolean).join(" · ");
          return <button key={id} type="button" aria-label={label} title={label} aria-pressed={active === id}
            data-tone={overflow ? "overflow" : !seconds ? "untimed" : "timed"} onClick={() => focusShot(id)}>
            <i style={{ height: (seconds ? 12 + (cards.length <= 8 ? 62 : 80) * seconds / max : 12) + "%" }}>
              {cards.length <= 8 && <span>{seconds ? seconds + "s" : "—"}</span>}
            </i>
          </button>;
        })}
      </div>
      <p className="flex flex-wrap gap-2 text-xs text-muted-foreground">
        {cards.some(c => !c.row.duration_seconds) && <span>○ {t("script_untimed")}</span>}
        {cards.some(c => c.row.duration_seconds && timings[c.id] > c.row.duration_seconds) && <span className="text-warn">● {t("script_overflow")}</span>}
      </p>
    </section>
    <section className="border-t pt-3">
      <h3 className="mb-2 font-semibold">{t("script_cast")}</h3>
      {!cast.length && <p className="text-xs text-muted-foreground">{t("script_no_cast")}</p>}
      {cast.map(({ name, type, count }) => {
        const [owner, derivative] = splitDerivativeReference(name);
        const sheet = sheets.find(s => s.asset_type === type && s.name === owner && (s.derivative ?? "") === derivative);
        return <button className="flex w-full cursor-pointer items-center gap-2 rounded-lg px-1 py-2 text-left hover:bg-muted"
          key={type + name} onClick={() => openFocus({ kind: "asset", asset_type: type, asset_id: name }, "assets")}>
          <span className="min-w-0 flex-1 truncate">@{name}</span>
          <span className="font-mono text-xs text-muted-foreground">×{count}</span>
          <span className="rounded-md bg-muted px-1.5 py-1 text-xs text-muted-foreground">
            {sheet ? t(`script_sheet_${sheet.status}`) : t("script_sheet_missing")}
          </span>
        </button>;
      })}
    </section>
    {source && <section className="border-t pt-3">
      <h3 className="mb-2 font-semibold">{t("script_links")}</h3>
      {paragraphs.map((p, index) => <div key={p.offset} className="mb-2 flex flex-wrap items-center gap-1">
        <button className="mr-auto cursor-pointer text-xs hover:underline" onClick={() => locate(index)}>¶ {index + 1}</button>
        {p.shots.map(id => <button className="sb-chip" key={id} onClick={() => focusShot(id)}>{id}</button>)}
        {!p.shots.length && <span className="text-xs text-muted-foreground">{t("source_unlinked")}</span>}
      </div>)}
    </section>}
    <div className="border-t pt-3">
      {reason && <p className="mb-2 text-xs text-muted-foreground">{reason}</p>}
      <Button className="w-full" variant="outline" disabled={busy || !!reason || view === "book"}
        onMouseEnter={() => { void import("./ScriptHistory"); }}
        onFocus={() => { void import("./ScriptHistory"); }}
        onClick={() => { setNotice(""); setHistory(true); }}>
        <History />{t("script_history")} {revision && "#" + revision}
      </Button>
    </div>
  </div>;
}
