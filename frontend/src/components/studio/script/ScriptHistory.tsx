import { useEffect, useState } from "react";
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
  const { history, setHistory, busy, notice, file, kind, commit } = useScript();
  return <Sheet open={!!history} onOpenChange={open => { if (!busy) setHistory(open); }}>
    <SheetContent className="sb-history data-[side=right]:w-[min(54rem,94vw)]">
      <SheetHeader><SheetTitle>{t("script_history")}</SheetTitle></SheetHeader>
      <SheetBody>
        {notice && <p role="alert" className="mb-3 text-warn">{notice}</p>}
        {file && <fieldset disabled={busy} className="min-w-0"><RevisionPair file={file} kind={kind} commit={commit}/></fieldset>}
      </SheetBody>
    </SheetContent>
  </Sheet>;
}

function RevisionPair({ file, kind, commit }: Props) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const [latest, setLatest] = useState<History>();
  const [left, setLeft] = useState<number>();
  const [right, setRight] = useState<number>();
  const [pair, setPair] = useState<EpisodeScriptSnapshot[]>();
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
  }, [location.project, file, retry]);
  useEffect(() => {
    if (!latest || !left || !right) return;
    let live = true;
    const read = (n: number) =>
      n === latest.revision ? latest : episodesApi.getScriptHistory(location.project, file, n);
    const from = read(left);
    void Promise.all([from, left === right ? from : read(right)])
      .then((data) => {
        if (live) setPair(data);
      })
      .catch(() => {
        if (live) setFailed(true);
      });
    return () => {
      live = false;
    };
  }, [latest, left, right, location.project, file]);
  if (failed) return <p role="alert">{t("script_history_error")}</p>;
  if (!latest || !left || !right) return <p>{t("common:loading")}</p>;
  const changes =
    pair && pair[0].revision === left && pair[1].revision === right ? differences(pair[0], pair[1], kind) : null;
  const selected = latest.history.find((rev) => rev.number === right);
  const canUndo = latest.history.some((rev) => rev.number === right - 1);
  const apply = async (op: "undo" | "undo_generation" | "restore") => {
    setConfirm(false);
    if (await commit(latest.revision, { op, revision: right })) return;
    // 写入失败后保留操作目标，重新展示它与最新稿的差异，等作者再次决定。
    setLatest(undefined);
    setRetry({ target: right });
  };
  return (
    <div className="space-y-4">
      <div className="glass-surface sticky top-0 z-10 grid grid-cols-2 gap-3 rounded-xl p-3">
        {[left, right].map((number, index) => (
          <label key={index} className="grid min-w-0 gap-1 text-sm">
            {t(index ? "script_target" : "script_compare")}
            <select
              className="focus-ring w-full cursor-pointer rounded-lg border border-input bg-background px-2.5 py-2 text-xs text-foreground"
              value={number}
              onChange={(event) => {
                setConfirm(false);
                (index ? setRight : setLeft)(Number(event.target.value));
              }}
            >
              {[...latest.history].reverse().map((rev) => (
                <option key={rev.number} value={rev.number}>
                  #{rev.number} · {t(`script_${rev.author.kind}`)} · {new Date(rev.created_at).toLocaleString()} ·{" "}
                  {rev.changed_ids.join(", ")}
                </option>
              ))}
            </select>
          </label>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        {selected && (
          <span className="wrap-anywhere">
            {t(`script_action_${selected.summary.replace("_after", "").replace("update", "edit")}`, {
              defaultValue: t("script_edit"),
            })}{" "}
            · {selected.changed_ids.join(", ")}
          </span>
        )}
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
      </div>
      {changes === null && <p role="status">{t("common:loading")}</p>}
      {changes?.length === 0 && <p className="text-muted-foreground">{t("script_identical")}</p>}
      {changes?.map(({ id, from, to }) => (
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
    </div>
  );
}
