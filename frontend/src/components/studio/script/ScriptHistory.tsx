import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { episodesApi } from "@/api/episodes";
import type { EpisodeScriptSnapshot, ScriptEditOperation, ScriptRevision } from "@/api/types";
import { Button } from "@/components/ui/button";
import { useStudio } from "../studio-context";
import { identity, rows, textFor, type Kind, type Shot } from "./content";

type History = EpisodeScriptSnapshot & { history: ScriptRevision[] };
type Props = {
  file: string;
  kind: Kind;
  commit: (base: number, operation: ScriptEditOperation) => Promise<boolean>;
};

export function ShotSummary({ kind, shot }: { kind: Kind; shot?: Shot }) {
  const { t } = useTranslation("dashboard");
  if (!shot) return <span className="text-muted-foreground">—</span>;
  const fields = [
    "characters_in_scene",
    "characters_in_segment",
    "characters_in_shot",
    "scenes",
    "props",
    "products_in_shot",
  ];
  return (
    <div className="min-w-0 space-y-2 whitespace-pre-wrap wrap-anywhere text-sm">
      <strong>
        {identity(shot, kind)} · {shot.duration_seconds ?? "—"} s
      </strong>
      <p>{textFor(shot, kind)}</p>
      {fields.map((key) =>
        Array.isArray(shot[key]) && shot[key].length > 0 ? (
          <p key={key}>
            {t(`script_${key.startsWith("characters_") ? "characters" : key}`)} · {shot[key].join(", ")}
          </p>
        ) : null,
      )}
      {(["source_text", "image_prompt", "video_prompt", "section", "note"] as const).map((key) =>
        shot[key] ? (
          <p className="text-muted-foreground" key={key}>
            {t(`script_${key}`)} · {String(shot[key])}
          </p>
        ) : null,
      )}
    </div>
  );
}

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

export function ScriptHistory({ file, kind, commit }: Props) {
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
    void Promise.all([read(left), read(right)])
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
      <div className="grid grid-cols-2 gap-3">
        {[left, right].map((number, index) => (
          <label key={index} className="grid min-w-0 gap-1 text-sm">
            {t(index ? "script_target" : "script_compare")}
            <select
              className="w-full rounded-lg border border-input bg-background p-2"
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
            onClick={() => (confirm ? void apply("restore") : setConfirm(true))}
          >
            {t(confirm ? "script_replace" : "script_restore", { number: right })}
          </Button>
        )}
      </div>
      {changes?.length === 0 && <p className="text-muted-foreground">{t("script_identical")}</p>}
      {changes?.map(({ id, from, to }) => (
        <div className="grid grid-cols-2 gap-4 border-t border-border pt-3" key={id}>
          {[from, to].map((entry, i) => (
            <div className="min-w-0" key={i}>
              {entry && (
                <span className="text-xs text-muted-foreground">
                  {t("script_position", { number: entry.position })}
                </span>
              )}
              <ShotSummary kind={kind} shot={entry?.shot} />
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}
