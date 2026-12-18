import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { materialsApi } from "@/api/materials";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "@/components/ui/dialog";
import { useProjectsStore } from "@/stores/projects-store";
import type { LibraryItem, MaterialImpact, MaterialRecord, MaterialTarget } from "@/types/materials";
import { errMsg } from "@/utils/async";
import { identity, kindOf, rows } from "../script/content";
import { control } from "./Gallery";

export type Action =
  | { kind: "delete"; items: MaterialRecord[] }
  | { kind: "rename" | "adopt" | "apply"; item: MaterialRecord }
  | { kind: "edit"; item: LibraryItem };

function Impact({ impact }: { impact: MaterialImpact }) {
  const { t } = useTranslation("dashboard");
  const active = [
    ...impact.active_usages.map((u) => u.file + " " + u.path),
    ...impact.active_tasks.map((u) => u.task_id + " · " + u.status),
  ];
  return (
    <div className="rounded-lg bg-muted p-3 text-xs wrap-anywhere">
      <p>
        {t("mat_usage")} ({active.length}) {active.join(", ")}
      </p>
      {[impact.current_timelines, impact.historical_revisions].map((entries, index) => (
        <p key={index}>
          {t(index ? "mat_history" : "mat_timelines")} ({entries.length}){" "}
          {entries
            .map(
              (row) =>
                (row.name || row.timeline_id) +
                " · " +
                t("studio_episode_number", { episode: row.episode }) +
                " · v" +
                row.revision,
            )
            .join(", ")}
        </p>
      ))}
    </div>
  );
}

export function MaterialActions({
  project,
  action,
  close,
  done,
}: {
  project?: string;
  action: Action;
  close: () => void;
  done: () => void;
}) {
  const { t } = useTranslation("dashboard");
  const data = useProjectsStore((s) => s.currentProjectData);
  const [busy, lock] = useState(false);
  const [error, warn] = useState("");
  const [name, rename] = useState(action.kind === "rename" ? action.item.name : "");
  const [targets, load] = useState<{ id: string; label: string }[]>();
  const [impact, report] = useState<MaterialImpact[]>();
  const [kind, select] = useState<MaterialTarget["target_kind"]>("asset_sheet");
  const [episode, setEpisode] = useState(data?.episodes[0]?.episode);
  const [target, pick] = useState("");
  const [audioAt, position] = useState(0);
  const file = data?.episodes.find((e) => e.episode === episode)?.script_file;
  const shots = action.kind === "apply" && (kind === "storyboard" || kind === "end_frame");
  const needsSelection =
    action.kind === "edit" || action.kind === "adopt" || (action.kind === "apply" && kind !== "style_reference");
  const assets = data
    ? (["characters", "scenes", "props", "products"] as const).flatMap((bucket) =>
        Object.keys(data[bucket] ?? {}).map((asset_name) => ({ asset_type: bucket.slice(0, -1), asset_name })),
      )
    : [];
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    async function read() {
      if (action.kind === "delete" && project) {
        const results: MaterialImpact[] = [];
        for (const item of action.items) {
          if (signal.aborted) return;
          results.push(await materialsApi.impact(project, item.id));
        }
        report(results);
      } else if (action.kind === "adopt") {
        const { projects } = await API.listProjects({ signal });
        if (!signal.aborted) load(projects.map((p) => ({ id: p.name, label: p.title || p.name })));
      } else if (action.kind === "edit" && project && episode) {
        const result = await API.listEditTimelines(project, episode, { signal });
        if (!signal.aborted) load(result.timelines.map((t) => ({ id: t.id, label: t.name })));
      } else if (shots && project && data && file) {
        const script = (await API.getScript(project, file, { signal }))?.script;
        const format = kindOf(data, script);
        if (!signal.aborted)
          load(rows(script, format).map((row) => ({ id: identity(row, format), label: identity(row, format) })));
      }
    }
    void read().catch((e: unknown) => {
      if (!signal.aborted) warn(errMsg(e));
    });
    return () => controller.abort();
  }, [action, project, data, episode, file, shots]);
  async function commit() {
    lock(true);
    try {
      if (action.kind === "delete") {
        const ids = action.items.map((i) => i.id);
        if (ids.length === 1) await materialsApi.remove(project, ids[0]);
        else await materialsApi.batchDelete(project, ids);
      } else if (action.kind === "rename") await materialsApi.patch(project, action.item.id, { name: name.trim() });
      else if (action.kind === "adopt") await materialsApi.adopt(target, action.item.id);
      else if (project && action.kind === "apply") {
        const request: MaterialTarget =
          kind === "style_reference"
            ? { target_kind: kind }
            : kind === "asset_sheet"
              ? { target_kind: kind, ...assets.find((a) => JSON.stringify([a.asset_type, a.asset_name]) === target)! }
              : { target_kind: kind, script_file: file!, unit_id: target };
        await materialsApi.apply(project, action.item.id, request);
        await refreshAfterWrite(project, t);
      } else if (project && action.kind === "edit") {
        const timeline = await API.getEditTimeline(project, target);
        const item = "id" in action.item ? action.item : await materialsApi.save(project, action.item);
        await API.editTimeline(project, target, {
          base_revision: timeline.revision,
          summary: t("mat_edit") + " · " + item.name,
          operations: [
            item.media_type === "audio"
              ? { op: "add_audio", material_id: item.id, role: "music", start: audioAt }
              : { op: "insert", material_id: item.id, after: timeline.clips.at(-1)?.id ?? null },
          ],
        });
      }
      done();
    } catch (e) {
      warn(errMsg(e));
      lock(false);
    }
  }
  const options =
    action.kind === "apply" && kind === "asset_sheet"
      ? assets.map((a) => ({
          id: JSON.stringify([a.asset_type, a.asset_name]),
          label: t("task_type_" + a.asset_type) + " · " + a.asset_name,
        }))
      : targets;
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !busy) close();
      }}
    >
      <DialogContent className="glass-surface">
        <DialogHeader>
          <DialogTitle>{action.kind === "delete" ? t("common:delete") : t("mat_" + action.kind)}</DialogTitle>
        </DialogHeader>
        <div className="grid gap-3 overflow-y-auto px-5 py-3">
          {action.kind === "delete" ? (
            <>
              <p>{t(project ? "mat_trash" : "mat_global_delete")}</p>
              {project && !impact && !error && <p role="status">{t("common:loading")}</p>}
              {action.items.map((item, i) => (
                <div key={item.id}>
                  <strong>{item.name}</strong>
                  {impact?.[i] && <Impact impact={impact[i]} />}
                </div>
              ))}
            </>
          ) : (
            <p className="truncate">{action.item.name}</p>
          )}
          {action.kind === "rename" && (
            <input
              aria-label={t("mat_name")}
              className={control}
              value={name}
              maxLength={255}
              onChange={(e) => rename(e.target.value)}
            />
          )}
          {action.kind === "apply" && (
            <select
              className={control}
              aria-label={t("mat_apply")}
              value={kind}
              onChange={(e) => {
                pick("");
                select(e.target.value as typeof kind);
              }}
            >
              {["asset_sheet", "storyboard", "end_frame", "style_reference"].map((k) => (
                <option key={k} value={k}>
                  {t("mat_" + k)}
                </option>
              ))}
            </select>
          )}
          {(shots || action.kind === "edit") && (
            <select
              className={control}
              aria-label={t("mat_episode")}
              value={episode}
              onChange={(e) => {
                setEpisode(Number(e.target.value));
                pick("");
                load(undefined);
              }}
            >
              {data?.episodes.map((e) => (
                <option key={e.episode} value={e.episode}>
                  {e.episode} · {e.title}
                </option>
              ))}
            </select>
          )}
          {needsSelection && (
            <select
              className={control}
              aria-label={t("mat_select")}
              value={target}
              onChange={(e) => pick(e.target.value)}
            >
              <option value="">{options?.length === 0 ? t("mat_empty") : t("mat_select")}</option>
              {options?.map((v) => (
                <option key={v.id} value={v.id}>
                  {v.label}
                </option>
              ))}
            </select>
          )}
          {action.kind === "edit" && action.item.media_type === "audio" && (
            <label>
              {t("mat_start_time")}{" "}
              <input
                className={control}
                type="number"
                min="0"
                step="0.1"
                value={audioAt}
                onChange={(e) => position(Math.max(0, Number(e.target.value)))}
              />
            </label>
          )}
          {action.kind === "edit" && !("id" in action.item) && <p>{t("mat_copy_edit")}</p>}
          {error && (
            <p role="alert" className="text-destructive">
              {error}
            </p>
          )}
        </div>
        <DialogFooter>
          <Button variant="ghost" disabled={busy} onClick={close}>
            {t("common:cancel")}
          </Button>
          <Button
            variant={action.kind === "delete" ? "destructive" : "default"}
            disabled={
              busy ||
              (action.kind === "delete" && !!project && !impact) ||
              (action.kind === "rename" && !name.trim()) ||
              (needsSelection && !options?.some((o) => o.id === target))
            }
            onClick={() => void commit()}
          >
            {t("common:confirm")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
