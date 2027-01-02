import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { materialsApi } from "@/api/materials";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "@/components/ui/dialog";
import { useProjectsStore } from "@/stores/projects-store";
import type { LibraryItem, MaterialImpact, MaterialRecord, MaterialTarget } from "@/types/materials";
import { errMsg } from "@/utils/async";
import { episodeDisplayName } from "@/utils/episode-display";
import { identity, kindOf, rows, textFor } from "../script/content";
import { StudioSelect } from "../shared/StudioSelect";
import { Input } from "@/components/ui/input";

export type Action =
  | { kind: "delete"; items: MaterialRecord[] }
  | { kind: "rename" | "adopt" | "apply"; item: MaterialRecord }
  | { kind: "edit"; item: LibraryItem };

function Impact({ impact }: { impact: MaterialImpact }) {
  const { t } = useTranslation("dashboard");
  const episodes = useProjectsStore((s) => s.currentProjectData?.episodes) ?? [];
  const episodeLabel = (id: number) => episodeDisplayName(episodes, id, t, true);
  const active = new Set(impact.active_usages.map(({ file }) => {
    if (file === "project.json") return t("studio_project_settings");
    const episode = episodes.find((e) => e.script_file === file || "scripts/" + e.script_file === file);
    return episode ? episodeLabel(episode.episode) : t("studio_stage_script");
  }));
  const running = impact.active_tasks.filter((task) => task.status === "running").length;
  if (impact.active_tasks.length) {
    active.add(t("studio_tasks_summary", { running, queued: impact.active_tasks.length - running }));
  }
  return (
    <div className="rounded-lg bg-muted p-3 text-xs wrap-anywhere">
      <p>
        {t("mat_usage")} ({impact.active_usages.length + impact.active_tasks.length}) {[...active].join(" · ")}
      </p>
      {[impact.current_timelines, impact.historical_revisions].map((entries, index) => (
        <p key={index}>
          {t(index ? "mat_history" : "mat_timelines")} ({entries.length}){" "}
          {entries
            .map(
              (row) =>
                [row.name, episodeLabel(row.episode), "v" + row.revision]
                  .filter(Boolean)
                  .join(" · "),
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
  const saved = useRef<MaterialRecord | null>(null);
  useEffect(() => {
    saved.current = null;
  }, [action]);
  const [name, rename] = useState(action.kind === "rename" ? action.item.name : "");
  const [targets, load] = useState<{ id: string; label: string }[]>();
  const [impact, report] = useState<MaterialImpact[]>();
  const [kind, select] = useState<MaterialTarget["target_kind"]>("asset_sheet");
  const [episode, setEpisode] = useState(data?.episodes[0]?.episode);
  const [target, pick] = useState("");
  function chooseTarget(value: string) {
    warn("");
    pick(value);
  }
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
          load(rows(script, format).map((row, index) => ({
            id: identity(row, format),
            label: [t("studio_shot_title", { id: index + 1 }), textFor(row, format).trim().slice(0, 48)]
              .filter(Boolean)
              .join(" · "),
          })));
      }
    }
    void read().catch((e: unknown) => {
      if (!signal.aborted) warn(errMsg(e));
    });
    return () => controller.abort();
  }, [action, project, data, episode, file, shots, t]);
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
              ? {
                  target_kind: kind,
                  ...assets.find((a) => JSON.stringify([a.asset_type, a.asset_name]) === target)!,
                }
              : { target_kind: kind, script_file: file!, unit_id: target };
        await materialsApi.apply(project, action.item.id, request);
        await refreshAfterWrite(project, t);
      } else if (project && action.kind === "edit") {
        const item = "id" in action.item ? action.item : (saved.current ??= await materialsApi.saveFromTarget(project, action.item));
        const timeline = await API.getEditTimeline(project, target);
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
            <Input
              aria-label={t("mat_name")}
              className="rounded-xl bg-muted/60"
              value={name}
              maxLength={255}
              onChange={(e) => rename(e.target.value)}
            />
          )}
          {action.kind === "apply" && (
            <StudioSelect
              className="w-full rounded-xl"
              label={t("mat_apply")}
              value={kind}
              disabled={busy}
              onChange={(v) => {
                chooseTarget("");
                select(v as typeof kind);
              }}
              options={["asset_sheet", "storyboard", "end_frame", "style_reference"].map((value) => ({
                value,
                label: t("mat_" + value),
              }))}
            />
          )}
          {(shots || action.kind === "edit") && (
            <StudioSelect
              className="w-full rounded-xl"
              label={t("mat_episode")}
              value={String(episode ?? "")}
              disabled={busy}
              onChange={(v) => {
                setEpisode(Number(v));
                chooseTarget("");
                load(undefined);
              }}
              options={
                data?.episodes.map((e) => ({
                  value: String(e.episode),
                  label: episodeDisplayName(data.episodes, e.episode, t, true),
                })) ?? []
              }
            />
          )}
          {needsSelection && (
            <StudioSelect
              className="w-full rounded-xl"
              label={t("mat_select")}
              value={target}
              disabled={busy}
              onChange={chooseTarget}
              options={[
                { value: "", label: options?.length === 0 ? t("mat_empty") : t("mat_select") },
                ...(options ?? []).map((v) => ({ value: v.id, label: v.label })),
              ]}
            />
          )}
          {action.kind === "edit" && action.item.media_type === "audio" && (
            <label>
              {t("mat_start_time")}{" "}
              <Input
                className="rounded-xl bg-muted/60"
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
