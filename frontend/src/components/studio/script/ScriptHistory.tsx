import { cn } from "cn";
import { ArrowRight } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { episodesApi } from "@/api/episodes";
import type { EpisodeScriptSnapshot, ScriptRevision } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { formatClockTime, formatShortDateTime, parseIsoTimestamp } from "@/utils/date-format";
import { useStudio } from "../studio-context";
import { identity, rows, shapes, shotAssetFields, type Kind, type Shot } from "./content";
import { ShotSummary } from "./ShotSummary";
import { useScript } from "./useScriptManuscript";

type History = EpisodeScriptSnapshot & { history: ScriptRevision[] };
type Props = {
  cache: Map<number, EpisodeScriptSnapshot>;
  file: string;
};

function differences(left: EpisodeScriptSnapshot, right: EpisodeScriptSnapshot, kind: Kind) {
  const index = ({ script }: EpisodeScriptSnapshot) =>
    new Map(rows(script, kind).map((shot, i) => [identity(shot, kind), { shot, position: i + 1 }] as const));
  const a = index(left);
  const b = index(right);
  return [...new Set([...a.keys(), ...b.keys()])].flatMap((id) => {
    const from = a.get(id);
    const to = b.get(id);
    return JSON.stringify(from) === JSON.stringify(to) ? [] : [{ id, from, to }];
  });
}

const wells = [
  "min-w-0 rounded-lg bg-card/80 px-3 py-2 text-sm leading-relaxed text-muted-foreground",
  "min-w-0 rounded-lg bg-primary/10 px-3 py-2 text-sm leading-relaxed text-foreground",
];

function ChangedFields({ before, after, kind }: { before: Shot; after: Shot; kind: Kind }) {
  const { t } = useTranslation("dashboard");
  const fields = [
    { key: shapes[kind].body, label: "script_" + shapes[kind].body },
    { key: "duration_seconds", label: "script_seconds" },
    { key: "utterances", label: "script_line" },
    ...shotAssetFields(kind),
    ...["source_text", "image_prompt", "video_prompt", "section", "note"].map(key => ({ key, label: "script_" + key })),
    { key: "image_model", label: "shots_image_model" },
    { key: "video_model", label: "shots_video_model" },
  ].filter(({ key }) => JSON.stringify(before[key]) !== JSON.stringify(after[key]));
  function display(shot: Shot, key: string) {
    if (key === "utterances") return shot.utterances?.map(line =>
      [line.speaker || t("script_voiceover"), line.text].join(" · ")).join("\n") || "—";
    const value = shot[key];
    if (Array.isArray(value)) return value.join(", ") || "—";
    return typeof value === "number" || typeof value === "string" ? value : "—";
  }
  return <dl className="space-y-3">
    {fields.map(({ key, label }) => <div key={key}>
      <dt className="mb-1 text-xs text-muted-foreground">{t(label)}</dt>
      <dd className="grid grid-cols-2 gap-2 whitespace-pre-wrap wrap-anywhere">
        <span className={wells[0]}>{display(before, key)}</span>
        <span className={wells[1]}>{display(after, key)}</span>
      </dd>
    </div>)}
  </dl>;
}

function RevisionTime({ stamp }: { stamp: string }) {
  const date = parseIsoTimestamp(stamp);
  const today = date.toDateString() === new Date().toDateString();
  return (
    <time className="ml-auto shrink-0 text-xs text-muted-foreground tabular-nums" dateTime={stamp} title={date.toLocaleString()}>
      {today ? formatClockTime(stamp) : formatShortDateTime(stamp)}
    </time>
  );
}

export default function ScriptHistory() {
  const { history, setHistory, busy, file } = useScript();
  const [cache] = useState(() => new Map<number, EpisodeScriptSnapshot>());
  if (!file) return null;
  return <Sheet open={!!history} onOpenChange={open => { if (!busy) setHistory(open); }}>
    <SheetContent className="sb-history surface-canvas bg-background data-[side=right]:w-[min(66rem,94vw)]">
      <RevisionPair cache={cache} file={file} />
    </SheetContent>
  </Sheet>;
}

function RevisionPair({ file, cache }: Props) {
  const { t } = useTranslation("dashboard");
  const { busy, notice, kind, commit, draft, sourceDirty, running } = useScript();
  const readOnly = !!draft || sourceDirty || running;
  const { location } = useStudio();
  const [latest, setLatest] = useState<History>();
  const [left, setLeft] = useState<number>();
  const [right, setRight] = useState<number>();
  const [limit, setLimit] = useState(30);
  const [allShots, setAllShots] = useState(false);
  const [, setLoaded] = useState(0);
  const [pending] = useState(() => new Map<number, Promise<void>>());
  const [failed, setFailed] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [retry, setRetry] = useState<{ target: number }>();
  useEffect(() => {
    let live = true;
    void episodesApi
      .getScriptHistory(location.project, file)
      .then((data) => {
        if (!live) return;
        if (retry && !data.history.some((rev) => rev.number === retry.target)) {
          setFailed(true);
          return;
        }
        cache.set(data.revision, { revision: data.revision, script: data.script });
        setLatest(data);
        setRight(retry?.target ?? data.revision);
        setLeft(retry ? data.revision : (data.history.at(-2)?.number ?? data.revision));
      })
      .catch(() => {
        if (live) setFailed(true);
      });
    return () => {
      live = false;
    };
  }, [location.project, file, retry, cache]);
  useEffect(() => {
    if (!latest || !left || !right) return;
    let live = true;
    function read(number: number) {
      if (cache.has(number)) return;
      if (!pending.has(number)) {
        const request = episodesApi.getScriptHistory(location.project, file, number)
          .then(({ revision, script }) => { cache.set(number, { revision, script }); })
          .finally(() => pending.delete(number));
        pending.set(number, request);
      }
      return pending.get(number);
    }
    if (!cache.has(left) || !cache.has(right)) {
      void Promise.all([read(left), read(right)]).then(() => {
        if (live) setLoaded(n => n + 1);
      }).catch(() => { if (live) setFailed(true); });
    }
    return () => { live = false; };
  }, [latest, left, right, location.project, file, cache, pending]);
  const before = left && cache.get(left);
  const after = right && cache.get(right);
  const changes = useMemo(() => before && after ? differences(before, after, kind) : null, [before, after, kind]);
  const header = <>
    <SheetHeader className="flex-row items-center gap-2 border-0 px-5 pt-4 pb-3">
      <SheetTitle>{t("script_history")}</SheetTitle>
      {latest && <span className="rounded-full bg-muted px-2 py-0.5 text-xs text-muted-foreground tabular-nums">
        {t("script_history_count", { count: latest.history.length })}
      </span>}
    </SheetHeader>
    {notice && <p role="alert" className="mb-3 px-5 text-warn">{notice}</p>}
  </>;
  if (failed) return <>{header}<p className="px-5" role="alert">{t("script_history_error")}</p></>;
  if (!latest || !left || !right) return <>{header}<div aria-busy className="m-4 h-24 rounded-xl bg-muted" /></>;
  const versions = [...latest.history].reverse();
  const selected = versions.find(rev => rev.number === right);
  const canUndo = latest.history.some((rev) => rev.number === right - 1);
  const apply = async (op: "undo" | "undo_generation" | "restore") => {
    setConfirm(false);
    if (await commit(latest.revision, { op, revision: right })) return;
    // 写入失败后保留操作目标，重新展示它与最新稿的差异，等作者再次决定。
    setLatest(undefined);
    setRetry({ target: right });
  };
  const compareFrom = (number: number | null) => {
    if (number === null) return;
    setLeft(number);
    setConfirm(false);
    setAllShots(false);
  };
  return <>
    {header}
    <fieldset disabled={busy} className="flex min-h-0 min-w-0 flex-1 gap-3 px-4 pb-4 max-md:flex-col">
      <nav aria-label={t("script_target")} className="w-[17rem] shrink-0 space-y-1.5 overflow-y-auto p-1 max-md:max-h-1/4 max-md:w-full">
        {versions.slice(0, limit).map((rev, index) => (
          <button key={rev.number} type="button" aria-current={rev.number === right ? "true" : undefined}
            className={cn(
              "block w-full cursor-pointer rounded-xl px-3 py-2.5 text-left transition-[background-color,box-shadow] duration-150 focus-visible:ring-2 focus-visible:ring-ring motion-reduce:transition-none",
              rev.number === right ? "bg-card shadow-xs ring-1 ring-primary/30" : "hover:bg-card/60",
            )}
            onClick={() => {
              setRight(rev.number);
              compareFrom(versions[index + 1]?.number ?? rev.number);
            }}>
            <span className="flex items-center gap-2">
              <strong className="font-mono text-sm">#{rev.number}</strong>
              <span className="truncate">{t(`script_action_${rev.summary.replace("_after", "").replace("update", "edit")}`, {
                defaultValue: t("script_edit"),
              })}</span>
              <RevisionTime stamp={rev.created_at} />
            </span>
            <span className="mt-1 flex items-center gap-1 text-xs text-muted-foreground" title={rev.changed_ids.join(", ")}>
              <span className="mr-1 shrink-0">{t(`script_${rev.author.kind}`)}</span>
              {rev.changed_ids.slice(0, 2).map(id => (
                <span className="truncate rounded-md bg-muted px-1.5 py-0.5 font-mono text-[11px]" key={id}>{id}</span>
              ))}
              {rev.changed_ids.length > 2 && (
                <span className="shrink-0">+{rev.changed_ids.length - 2}</span>
              )}
            </span>
          </button>
        ))}
        {versions.length > limit && <Button variant="ghost" size="sm" onClick={() => setLimit(limit + 30)}>{t("script_older")}</Button>}
      </nav>
      <div className="surface-island flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
        <div className="flex flex-wrap items-center gap-2 border-b border-border/60 px-4 py-3">
          <div className="flex flex-wrap items-center gap-1.5 text-sm">
            <Select<number> value={left} onValueChange={compareFrom} disabled={busy}>
              <SelectTrigger size="sm" aria-label={t("script_compare")} className="py-0 font-mono tabular-nums data-[size=sm]:h-8">
                <SelectValue>#{left}</SelectValue>
              </SelectTrigger>
              <SelectContent alignItemWithTrigger={false} align="start" className="min-w-24 font-mono tabular-nums">
                {versions.map(rev => <SelectItem value={rev.number} key={rev.number}>#{rev.number}</SelectItem>)}
              </SelectContent>
            </Select>
            <ArrowRight aria-hidden className="size-3.5 text-muted-foreground" />
            <span className="inline-flex h-8 items-center rounded-lg bg-primary/10 px-2.5 font-mono text-sm font-semibold text-primary">
              #{right}
            </span>
            {right !== latest.revision && left !== latest.revision && (
              <Button size="sm" variant="ghost" className="rounded-full text-muted-foreground" onClick={() => compareFrom(latest.revision)}>
                {t("script_vs_latest")}
              </Button>
            )}
          </div>
          <fieldset disabled={readOnly} className="ml-auto flex min-w-0 flex-wrap items-center justify-end gap-2 empty:hidden">
            {canUndo && (
              <Button variant="outline" disabled={!changes} onClick={() => void apply("undo")}>
                {t("script_undo", { number: right })}
              </Button>
            )}
            {selected?.generation_id && (
              <Button variant="outline" disabled={!changes} onClick={() => void apply("undo_generation")}>
                {t("script_undo_generation")}
              </Button>
            )}
            {right !== latest.revision && (
              <Button
                variant={confirm ? "destructive" : "outline"}
                disabled={!changes}
                onClick={() => {
                  if (confirm) return void apply("restore");
                  setLeft(latest.revision);
                  setConfirm(true);
                }}
              >
                {t(confirm ? "script_replace" : "script_restore", { number: right })}
              </Button>
            )}
          </fieldset>
        </div>
        <div key={left + "/" + right} className="min-h-0 flex-1 space-y-3 overflow-y-auto p-4">
          {changes === null && <div aria-busy className="h-24 rounded-lg bg-muted" />}
          {changes?.length === 0 && <p className="text-muted-foreground">{t("script_identical")}</p>}
          {changes?.slice(0, allShots ? undefined : 30).map(({ id, from, to }) => (
            <section className="rounded-xl bg-muted/35 p-4 ring-1 ring-border/50" key={id}>
              <h3 className="mb-2 flex items-center text-sm text-muted-foreground">
                <span className="sb-id">{id}</span>
                {t(!from ? "script_action_insert" : !to ? "script_action_remove" : from.position !== to.position ? "script_action_move" : "script_action_edit")}
                {from && to && from.position !== to.position && <span className="ml-1 tabular-nums">{from.position} → {to.position}</span>}
              </h3>
              {from && to ? (
                <ChangedFields kind={kind} before={from.shot} after={to.shot} />
              ) : (
                <div className="grid grid-cols-2 gap-2">
                  {[from, to].map((entry, i) => (
                    <div className={wells[i]} key={i}>
                      {entry && (
                        <span className="text-xs text-muted-foreground">
                          {t("script_position", { number: entry.position })}
                        </span>
                      )}
                      <ShotSummary kind={kind} shot={entry?.shot} />
                    </div>
                  ))}
                </div>
              )}
            </section>
          ))}
          {!allShots && changes && changes.length > 30 && <Button variant="outline" onClick={() => setAllShots(true)}>
            {t("script_expand_shots", { n: changes.length - 30 })}
          </Button>}
        </div>
      </div>
    </fieldset>
  </>;
}
