import { useRef, useState } from "react";
import { useLocation } from "wouter";
import { useTranslation } from "react-i18next";
import { ArrowDown, ArrowUp, History, Plus, Trash2 } from "lucide-react";
import { enqueueScriptWriting } from "@/actions/generation";
import { isResourceBusy, useActiveResourceIds, useLatestTasksByResource } from "@/stores/tasks-store";
import { errMsg } from "@/utils/async";
import { episodesApi } from "@/api/episodes";
import { ScriptEditCommandError } from "@/api/errors";
import type { EpisodeScriptSnapshot, ScriptEditOperation } from "@/api/types";
import { refreshAfterWrite } from "@/components/canvas/shared/refreshAfterWrite";
import { useConfirmLeave, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { ButtonGroup } from "@/components/ui/button-group";
import { Button } from "@/components/ui/button";
import { EpisodeSourceView, WholeBook } from "./EpisodeSourceView";
import { useAppStore } from "@/stores/app-store";
import { episodeDisplayName } from "@/utils/episode-display";
import { useAssistantStore } from "@/stores/assistant-store";
import { normalizeScriptFile, useProjectsStore } from "@/stores/projects-store";
import { useStudio, useStudioProject } from "../studio-context";
import { buildStudioPath } from "../studio-location";
import { blank, identity, kindOf, rows, shapes, splitDuration, splitShot, textFor, type Kind, type Shot } from "./content";
import { ScriptHistory, ShotSummary } from "./ScriptHistory";
import { ShotForm } from "./ShotForm";

function useManuscript() {
  const { location } = useStudio();
  const project = useStudioProject();
  const episode = project?.episodes.find((entry) => entry.episode === location.episode);
  const file = normalizeScriptFile(episode?.script_file);
  const script = useProjectsStore((s) => (file ? s.currentScripts[file] : undefined));
  const revision = useProjectsStore(({ activeEpisodeScript: active }) =>
    active.projectName === location.project &&
    active.episode === location.episode &&
    active.scriptFile === file &&
    active.status === "ready"
      ? active.revision
      : null,
  );
  const kind = project ? kindOf(project, script) : "segments";
  return { episode, file, revision, kind, items: rows(script, kind), writing: script?.metadata?.writing };
}

export function ScriptInspector() {
  const { t } = useTranslation("dashboard");
  const { items, kind, revision } = useManuscript();
  const missing = items.filter((shot) => !shot.duration_seconds);
  return (
    <div className="space-y-3 p-3 text-sm">
      <h3 className="font-medium">
        {t("studio_stage_script")} {revision && <span className="text-muted-foreground">#{revision}</span>}
      </h3>
      <p>{t("script_total", { count: items.reduce((sum, item) => sum + (item.duration_seconds ?? 0), 0) })}</p>
      {missing.length > 0 && (
        <p className="text-muted-foreground wrap-anywhere">
          {t("script_untimed")} · {missing.map((item) => identity(item, kind)).join(", ")}
        </p>
      )}
      <p className="text-muted-foreground">{t("script_rhythm")}</p>
    </div>
  );
}

interface Draft {
  file: string;
  kind: Kind;
  base: number;
  original?: Shot;
  after: string | null;
  parts: Shot[];
  // 仅拆镜时记录。手改即使碰巧与某次平分相同，后续冲突也要保留。
  autoDuration?: boolean[];
}

function changedFields(original: Shot, part: Shot) {
  return Object.fromEntries(
    Object.entries(part).filter(
      ([key, value]) => JSON.stringify(value) !== JSON.stringify(original[key]),
    ),
  );
}

export function ScriptEditor({
  episode,
  status,
}: {
  episode: number;
  status: "missing" | "loading" | "ready" | "error";
}) {
  const { t } = useTranslation("dashboard");
  const { location, openFocus } = useStudio();
  const project = location.project;
  const { episode: meta, file, revision, kind, items, writing } = useManuscript();
  // 草稿连同开始编辑时看到的版本、锚点一起保留，后台刷新只更新列表。
  const [draft, setDraft] = useState<Draft>();
  const [review, setReview] = useState<EpisodeScriptSnapshot>();
  const [history, setHistory] = useState(false);
  const confirmLeave = useConfirmLeave();
  const projectData = useStudioProject();
  const ad = projectData?.content_mode === "ad";
  const [view, setView] = useState<"body" | "episode" | "compare" | "book">("body");
  const source = view === "episode" || view === "compare";
  const editor = useRef<HTMLDivElement>(null);
  const [, navigate] = useLocation();
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [remove, setRemove] = useState<{ base: number; id: string }>();
  const slot = `episode-${episode}`;
  const running = useActiveResourceIds("text_script_writing", project).has(slot);
  const latestTask = useLatestTasksByResource(project, "text_script_writing").get(slot);
  const [redo, setRedo] = useState<number>();
  // 流式写稿提交前没有输出用量，沿用审批卡的缺价提示。
  const writingPrice = t("agent_approval_estimate_unknown");
  async function write(replace?: number) {
    if (isResourceBusy("text_script_writing", project, slot)) return;
    setRedo(undefined);
    setNotice("");
    const returnToScript = () => navigate(buildStudioPath({ ...location, session: null, approvalId: null }));
    const { pushToast } = useAppStore.getState();
    try {
      const { deduped } = await enqueueScriptWriting({ project, episode, redo: replace });
      if (!editor.current) {
        const name = episodeDisplayName(projectData?.episodes ?? [], episode, t);
        pushToast(deduped ? t("enqueue_deduped_toast") : t("writing_submitted", { name }), "info", {
          action: { label: t("writing_view_task"), onClick: returnToScript },
        });
      } else if (deduped) pushToast(t("enqueue_deduped_toast"), "info");
    } catch (error) {
      if (editor.current) setNotice(errMsg(error));
      else pushToast(t("submit_failed", { message: errMsg(error) }), "error", {
        action: { label: t("script_back"), onClick: returnToScript },
      });
    }
  }
  const at = (i: number) => (items[i] ? identity(items[i], kind) : null);
  const discard = () => {
    setDraft(undefined);
    setReview(undefined);
    setNotice("");
  };
  const refresh = () => refreshAfterWrite(project, t, { scope: { episodes: [episode], assets: true } });

  async function begin(after: string | null, original?: Shot, selection = "") {
    setNotice("");
    setRemove(undefined);
    setRedo(undefined);
    let base = revision;
    let path = file;
    if (status === "missing") {
      setBusy(true);
      try {
        const start = await episodesApi.startBlankScript(project, episode);
        path = normalizeScriptFile(start.script_file);
        const snapshot = await episodesApi.getScript(project, start.script_file);
        if ((await refresh()) !== "success") return;
        if (!snapshot || rows(snapshot.script, kind).length) {
          setNotice(t("script_reload"));
          return;
        }
        base = snapshot.revision;
      } catch (error) {
        setNotice(String(error));
        return;
      } finally {
        setBusy(false);
      }
    }
    if (!base || !path) return;
    setView("body");
    setDraft({ base, file: path, kind, original, after, parts: [original ?? blank(kind, selection)] });
  }

  async function commit(base: number, operation: ScriptEditOperation, ...following: ScriptEditOperation[]) {
    const path = draft?.file ?? file;
    if (!path || busy) return false;
    setBusy(true);
    setNotice("");
    setReview(undefined);
    try {
      const result = await episodesApi.editScriptBatch(project, {
        episode,
        expected_script_file: path,
        expected_revision: base,
        operations: [operation, ...following],
      });
      // 写入已生效，不能让用户重提同一批操作。刷新失败时留在当前页。
      discard();
      setHistory(false);
      setRemove(undefined);
      if ((await refresh()) !== "success") return false;
      if (result.warnings?.length) {
        const ids = [...new Set(result.warnings.map((w) => w.unit_id ?? w.name).filter(Boolean))];
        setNotice(t("script_warning", { ids: ids.join(", ") }));
      }
      return true;
    } catch (error) {
      if (
        error instanceof ScriptEditCommandError &&
        error.result.problems.some((p) => p.code === "revision_conflict")
      ) {
        const ids = [...new Set(error.result.changes?.flatMap((row) => row.changed_ids))];
        setNotice(t("script_conflict", { number: error.result.revision, ids: ids.join(", ") }));
        if (draft) setReview((await episodesApi.getScript(project, path).catch(() => null)) ?? undefined);
        else await refresh();
      } else setNotice(error instanceof Error ? error.message : String(error));
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    if (!draft) return true;
    const { base, original, after, parts } = draft;
    if (!original) {
      if (parts.length === 1) return commit(base, { op: "insert_after", after_id: after, item: parts[0] });
      // 临时标识只在这一批内用来指向第一镜。两个正式镜号均在服务端持锁分配。
      return commit(
        base,
        { op: "insert_after", after_id: after, item: { ...parts[0], [shapes[draft.kind].id]: "draft" } },
        { op: "insert_after", after_id: "draft", item: parts[1] },
      );
    }
    const id = identity(original, draft.kind);
    if (parts.length > 1) return commit(base, { op: "split", id, parts });
    const fields = changedFields(original, parts[0]);
    if (!Object.keys(fields).length) {
      discard();
      return true;
    }
    return commit(base, { op: "update", id, fields });
  }
  function allowNavigation(to: string) {
    const here = new URL(buildStudioPath(location), window.location.origin);
    const target = new URL(to, here);
    if (target.origin !== here.origin || target.pathname !== here.pathname) return false;
    for (const url of [here, target]) {
      url.searchParams.delete("session");
      url.searchParams.delete("approval");
      url.searchParams.sort();
    }
    return target.search === here.search;
  }
  useLeaveGuard({ dirty: !!draft, saving: busy, save, discard, allowNavigation });

  const latest = review && draft ? rows(review.script, draft.kind) : [];
  const focus = draft?.original ? identity(draft.original, draft.kind) : draft?.after;
  const current = latest.find((item) => identity(item, kind) === focus);
  const anchor = current ? focus : latest.length ? identity(latest[latest.length - 1], kind) : null;
  function adopt() {
    if (!draft || !review) return;
    const { original, autoDuration } = draft;
    // 拆镜会复制原稿。各段只保留相对原稿实际改动的字段，其他字段以核对过的版本为准。
    const parts = original && current
      ? draft.parts.map((part, i) => {
          const merged = { ...current, ...changedFields(original, part) };
          if (autoDuration) {
            merged.duration_seconds = autoDuration[i] ? splitDuration(current.duration_seconds, i) : part.duration_seconds;
          }
          return merged;
        })
      : draft.parts;
    setDraft({ ...draft, base: review.revision, original: draft.original && current, after: anchor ?? null, parts });
    setReview(undefined);
    setNotice("");
  }

  function changeView(next: typeof view) {
    if (view === next) return;
    function switchView() {
      setNotice("");
      setRemove(undefined);
      setRedo(undefined);
      setView(next);
    }
    if (source && (next === "episode" || next === "compare")) switchView();
    else confirmLeave(switchView);
  }

  function askAgent(selection?: string) {
    const assistant = useAssistantStore.getState();
    if (!location.session) assistant.setIsDraftSession(true);
    const request = [t("script_request", { episode }), selection && t("source_handoff"), selection];
    assistant.setInput([assistant.input, ...request].filter(Boolean).join("\n"));
    openFocus({ kind: "session", session_id: location.session ?? "new" });
  }

  const canEdit = !!meta && (status === "missing" || (status === "ready" && !!revision));
  return (
    <div ref={editor} className="min-h-0 flex-1 relative overflow-y-auto px-4 pb-6">
      <fieldset disabled={busy} className="mx-auto min-w-0 max-w-4xl space-y-4 py-3">
        {!draft && !history && meta && <nav className="flex flex-wrap items-center gap-1 border-b pb-2">
          <ButtonGroup>
          {(["body", "episode", "compare"] as const).map(next =>
            <Button key={next} size="sm"
              variant={next === view ? "secondary" : "ghost"} aria-pressed={next === view}
              disabled={next === "compare" && !canEdit}
              onClick={() => changeView(next)}>{t(`source_${next}`)}</Button>
          )}
          </ButtonGroup>
          {!ad && <Button size="sm" variant={view === "book" ? "secondary" : "ghost"} aria-pressed={view === "book"} onClick={() => changeView("book")}>{t("source_book")}</Button>}
        </nav>}
        {notice && (
          <p role="alert" className="rounded-lg bg-muted p-3 text-sm wrap-anywhere">
            {notice}
          </p>
        )}
        {draft ? (
          <>
            <div className="sticky top-0 z-sticky flex flex-wrap items-center gap-2 bg-background py-2">
              <strong className="mr-auto">
                {draft.original ? identity(draft.original, draft.kind) : t("script_add")} · #{draft.base}
              </strong>
              <Button variant="ghost" onClick={discard}>
                {t("common:cancel")}
              </Button>
              <Button onClick={() => void save()}>{t("common:save")}</Button>
            </div>
            {review && (
              <section className="space-y-3 rounded-lg border border-border p-3">
                <h3>{t("script_current", { number: review.revision })}</h3>
                {draft.original ? (
                  <ShotSummary kind={draft.kind} shot={current} />
                ) : (
                  latest.map((item) => <ShotSummary key={identity(item, draft.kind)} kind={draft.kind} shot={item} />)
                )}
                {(!draft.original || current) && (
                  <Button variant="outline" onClick={adopt}>
                    {draft.original ? t("script_adopt") : t("script_reanchor", { id: anchor ?? t("script_start") })}
                  </Button>
                )}
              </section>
            )}
            {draft.parts.map((value, i) => (
              <div key={`${draft.base}-${draft.parts.length}-${i}`} className="border-t border-border pt-4">
                {draft.parts.length > 1 && <h3 className="mb-3 font-medium">{t("script_part", { number: i + 1 })}</h3>}
                <ShotForm
                  kind={draft.kind}
                  value={value}
                  firstPart={i === 0}
                  patch={(patch) =>
                    setDraft({
                      ...draft,
                      parts: draft.parts.map((p, j) => (i === j ? { ...p, ...patch } : p)),
                      autoDuration: draft.autoDuration?.map((auto, j) =>
                        i === j && "duration_seconds" in patch ? false : auto,
                      ),
                    })
                  }
                  split={
                    draft.parts.length === 1
                      ? () => {
                          const parts = splitShot(value, draft.kind);
                          const auto = value.duration_seconds === draft.original?.duration_seconds;
                          setDraft({ ...draft, parts, autoDuration: [auto, auto] });
                        }
                      : undefined
                  }
                />
              </div>
            ))}
          </>
        ) : history && file ? (
          <>
            <Button
              variant="outline"
              onClick={() => {
                setHistory(false);
                setNotice("");
              }}
            >
              {t("script_back")}
            </Button>
            <ScriptHistory file={file} kind={kind} commit={commit} />
          </>
        ) : view === "book" ? (
          <WholeBook/>
        ) : source ? (
          <EpisodeSourceView
            episode={episode}
            items={items}
            kind={kind}
            compare={view === "compare" && canEdit}
            create={canEdit ? (selection) => begin(at(items.length - 1), undefined, selection) : undefined}
            askAgent={askAgent}
            allowNavigation={allowNavigation}
          />
        ) : (
          canEdit && (
            <>
              <div className="flex flex-wrap items-center gap-2">
                <Button disabled={running} onClick={() => void write()}>
                  {t(running ? "writing_active" : items.length ? "writing_continue" : "writing_start")}
                  {!running && ` · ${writingPrice}`}
                </Button>
                <Button variant="outline" onClick={() => void begin(at(items.length - 1))}>
                  <Plus />
                  {t(items.length ? "script_add" : "script_first")}
                </Button>
                <Button variant="outline" onClick={() => askAgent()}>
                  {t("script_agent")}
                </Button>
                {revision && writing && (
                  <Button variant="outline" disabled={running}
                    onClick={() => void commit(revision, { op: "undo_generation", revision: writing.revision })}>
                    {t("script_undo_generation")}
                  </Button>
                )}
                {revision && items.length > 0 && (
                  <Button variant="ghost" disabled={running} onClick={() => setRedo(revision)}>
                    {t("writing_redo")}
                  </Button>
                )}
                {revision && (
                  <Button
                    variant="ghost"
                    onClick={() => {
                      setRedo(undefined);
                      setHistory(true);
                      setNotice("");
                      setRemove(undefined);
                    }}
                  >
                    <History />
                    {t("script_history")}
                  </Button>
                )}
              </div>
              {redo && redo === revision && !running && (
                <div role="alert" className="flex flex-wrap items-center gap-2 rounded-lg border border-destructive p-3 text-sm">
                  <p className="flex-1 basis-full">{t("writing_warning")}</p>
                  <Button variant="destructive" onClick={() => void write(redo)}>
                    {t("writing_replace")} · {writingPrice}
                  </Button>
                  <Button variant="outline" onClick={() => setRedo(undefined)}>{t("common:cancel")}</Button>
                </div>
              )}
              {!running && latestTask?.status === "failed" && (
                <p role="alert" className="text-sm wrap-anywhere">{latestTask.error_message}</p>
              )}
              {revision &&
                items.map((shot, i) => {
                  const id = identity(shot, kind);
                  return (
                    <article key={id} className="space-y-2 border-t border-border pt-3">
                      <button
                        type="button"
                        onClick={() => void begin(null, shot)}
                        className="w-full cursor-pointer rounded-md p-2 text-left hover:bg-muted"
                      >
                        <strong className="text-sm tabular-nums">
                          {id} · {shot.duration_seconds ?? "—"} s
                        </strong>
                        <p className="mt-1 whitespace-pre-wrap wrap-anywhere">
                          {textFor(shot, kind) || t("script_edit")}
                        </p>
                      </button>
                      <div className="flex flex-wrap items-center gap-1">
                        <Button size="sm" variant="outline" onClick={() => void begin(id)}>
                          <Plus />
                          {t("script_after")}
                        </Button>
                        <Button
                          size="icon-sm"
                          variant="ghost"
                          aria-label={t("script_up")}
                          disabled={!i}
                          onClick={() => void commit(revision, { op: "move_after", id, after_id: at(i - 2) })}
                        >
                          <ArrowUp />
                        </Button>
                        <Button
                          size="icon-sm"
                          variant="ghost"
                          aria-label={t("script_down")}
                          disabled={i === items.length - 1}
                          onClick={() => void commit(revision, { op: "move_after", id, after_id: at(i + 1) })}
                        >
                          <ArrowDown />
                        </Button>
                        {remove?.id === id ? (
                          <>
                            <Button
                              size="sm"
                              variant="destructive"
                              onClick={() => void commit(remove.base, { op: "remove", id })}
                            >
                              {t("script_delete", { id })}
                            </Button>
                            <Button size="sm" variant="ghost" onClick={() => setRemove(undefined)}>
                              {t("common:cancel")}
                            </Button>
                          </>
                        ) : (
                          <Button
                            size="icon-sm"
                            variant="ghost"
                            aria-label={t("script_delete", { id })}
                            onClick={() => setRemove({ base: revision, id })}
                          >
                            <Trash2 />
                          </Button>
                        )}
                      </div>
                    </article>
                  );
                })}
            </>
          )
        )}
      </fieldset>
    </div>
  );
}
