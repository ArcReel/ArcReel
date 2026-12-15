import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { episodesApi } from "@/api/episodes";
import type { EpisodeScriptSnapshot, ScriptEditOperation, ScriptRevision } from "@/api/types";
import { Button } from "@/components/ui/button";
import { useStudio } from "../studio-context";
import { identity, rows, shapes, shotAssetFields, type Kind, type Shot } from "./content";

import { ShotSummary } from "./ShotSummary";
import { Sheet, SheetContent, SheetHeader, SheetTitle, SheetBody } from "@/components/ui/sheet";
import { useScript } from "./useScriptManuscript";

type History = EpisodeScriptSnapshot & { history: ScriptRevision[] };
type Props = {
  readOnly: boolean;
  cache: Map<number, EpisodeScriptSnapshot>;
  file: string;
  kind: Kind;
  commit: (base: number, operation: ScriptEditOperation) => Promise<boolean>;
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
        <span className="rounded-lg bg-muted p-2">{display(before, key)}</span>
        <span className="rounded-lg bg-primary/10 p-2">{display(after, key)}</span>
      </dd>
    </div>)}
  </dl>;
}

export default function ScriptHistory() {
  const { t } = useTranslation("dashboard");
  const { history, setHistory, busy, notice, file, kind, commit, draft, sourceDirty, running } = useScript();
  const [cache] = useState(() => new Map<number, EpisodeScriptSnapshot>());
  return <Sheet open={!!history} onOpenChange={open => { if (!busy) setHistory(open); }}>
    <SheetContent className="sb-history data-[side=right]:w-[min(66rem,94vw)]">
      <SheetHeader><SheetTitle>{t("script_history")}</SheetTitle></SheetHeader>
      <SheetBody className="flex flex-col overflow-hidden p-0">
        {notice && <p role="alert" className="mb-3 text-warn">{notice}</p>}
        {file && <fieldset disabled={busy} className="flex min-h-0 min-w-0 flex-1 flex-col"><RevisionPair readOnly={!!draft || sourceDirty || running} cache={cache} file={file} kind={kind} commit={commit}/></fieldset>}
      </SheetBody>
    </SheetContent>
  </Sheet>;
}

function RevisionPair({ file, kind, commit, cache, readOnly }: Props) {
  const { t } = useTranslation("dashboard");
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
  if (failed) return <p role="alert">{t("script_history_error")}</p>;
  if (!latest || !left || !right) return <div aria-busy className="m-4 h-24 rounded-xl bg-muted" />;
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
  return (
    <div className="grid min-h-0 flex-1 grid-cols-[32%_1fr]">
      <nav aria-label={t("script_target")} className="min-w-0 overflow-y-auto border-r p-2">
        {versions.slice(0, limit).map((rev, index) => (
          <button key={rev.number} type="button" aria-current={rev.number === right ? "true" : undefined}
            className="block w-full rounded-xl p-3 text-left hover:bg-muted aria-current:bg-primary/10"
            onClick={() => {
              setConfirm(false);
              setAllShots(false);
              setRight(rev.number);
              setLeft(versions[index + 1]?.number ?? rev.number);
            }}>
            <span className="flex flex-wrap items-center gap-2">
              <strong className="font-mono">#{rev.number}</strong>
              <span className="rounded-md bg-muted px-1.5 text-xs">{t(`script_${rev.author.kind}`)}</span>
            </span>
            <time className="block text-xs text-muted-foreground" dateTime={rev.created_at}>{new Date(rev.created_at).toLocaleString()}</time>
            <span className="my-1 block">{t(`script_action_${rev.summary.replace("_after", "").replace("update", "edit")}`, {
              defaultValue: t("script_edit"),
            })}</span>
            <span className="flex flex-wrap gap-1 font-mono text-xs">
              {rev.changed_ids.slice(0, 4).map(id => <span className="rounded border px-1" key={id}>{id}</span>)}
              {rev.changed_ids.length > 4 && <span>+{rev.changed_ids.length - 4}</span>}
            </span>
          </button>
        ))}
        {versions.length > limit && <Button variant="ghost" size="sm" onClick={() => setLimit(limit + 30)}>{t("script_older")}</Button>}
      </nav>
      <div className="flex min-h-0 min-w-0 flex-col">
        <div className="flex flex-wrap items-center gap-2 border-b p-3 text-sm">
          <select aria-label={t("script_compare")} className="rounded-lg bg-muted px-2 py-1.5" value={left}
            onChange={e => { setLeft(Number(e.target.value)); setConfirm(false); setAllShots(false); }}>
            {versions.map(rev => <option value={rev.number} key={rev.number}>#{rev.number}</option>)}
          </select>
          <strong className="mr-auto font-mono">→ #{right}</strong>
          {right !== latest.revision && left !== latest.revision && <Button size="sm" variant="ghost"
            onClick={() => { setLeft(latest.revision); setAllShots(false); }}>{t("script_vs_latest")}</Button>}
        </div>
        <fieldset disabled={readOnly} className="flex flex-wrap items-center gap-2 px-3 pt-2 empty:hidden">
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
        <div key={left + "/" + right} className="min-h-0 flex-1 space-y-3 overflow-y-auto p-3">
          {changes === null && <div aria-busy className="h-24 rounded-lg bg-muted" />}
          {changes?.length === 0 && <p className="text-muted-foreground">{t("script_identical")}</p>}
          {changes?.slice(0, allShots ? undefined : 30).map(({ id, from, to }) => (
            <section className="rounded-xl border p-3" key={id}>
              <h3 className="mb-2 flex gap-2 font-medium">
                <span className="sb-id">{id}</span>
                {t(!from ? "script_action_insert" : !to ? "script_action_remove" : from.position !== to.position ? "script_action_move" : "script_action_edit")}
                {from && to && from.position !== to.position && <span>{from.position} → {to.position}</span>}
              </h3>
              {from && to ? <ChangedFields kind={kind} before={from.shot} after={to.shot}/> : <div className="grid grid-cols-2 gap-2">
              {[from, to].map((entry, i) => (
                <div className={`min-w-0 rounded-lg p-2 ${i ? "bg-primary/5" : "bg-muted/60"}`} key={i}>
                  {entry && (
                    <span className="text-xs text-muted-foreground">
                      {t("script_position", { number: entry.position })}
                    </span>
                  )}
                  <ShotSummary kind={kind} shot={entry?.shot} />
                </div>
              ))}
              </div>}
            </section>
          ))}
          {!allShots && changes && changes.length > 30 && <Button variant="outline" onClick={() => setAllShots(true)}>
            {t("script_expand_shots", { n: changes.length - 30 })}
          </Button>}
        </div>
      </div>
    </div>
  );
}
