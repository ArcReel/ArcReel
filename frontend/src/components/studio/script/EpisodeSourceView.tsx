import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { enqueueEpisodePlanning, EPISODE_PLANNING_SLOTS } from "@/actions/generation";
import { episodesApi } from "@/api/episodes";
import { ApiRequestError } from "@/api/errors";
import { projectsApi } from "@/api/projects";
import { SourceKindSelect } from "@/components/canvas/episodes/SourceKindSelect";
import { refreshAfterWrite } from "@/components/canvas/shared/refreshAfterWrite";
import { useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import type { ProjectData } from "@/types";
import type { EpisodeSource, SourceKind, WholeSource } from "@/types/projects/episodes-view";
import { isResourceBusy, useActiveEpisodePlan, useActiveResourceIds } from "@/stores/tasks-store";
import { errMsg } from "@/utils/async";
import { SOURCE_FILE_ACCEPT, SOURCE_FILE_FORMATS_LABEL } from "@/utils/projects/source-files";
import { episodeSourceCharCount } from "@/utils/tasks/text-task-progress";
import { useStudio, useStudioProject } from "../studio-context";
import { identity, textFor, type Kind, type Shot } from "./content";

const AGENT_PASSAGE_LIMIT = 500;

interface SourceProps {
  episode: number;
  items: Shot[];
  kind: Kind;
  compare: boolean;
  create?: (selection: string) => Promise<void>;
  askAgent: (selection: string) => void;
  allowNavigation: (to: string) => boolean;
}

interface Replacement {
  old_text: string;
  new_text: string;
}

// 与服务端 claim_story 一致，手写原文的集也会占用首次导入机会。
function willGenerateStory(project: ProjectData | null) {
  return (
    !!project &&
    project.content_mode !== "ad" &&
    !project.story_initialized &&
    !Object.keys(project.overview ?? {}).length &&
    !project.whole_source_files?.length &&
    !project.episodes.some((episode) => episode.source_origin === "own")
  );
}

function useSourceFeedback(project: string) {
  const { t } = useTranslation("dashboard");
  const [message, setMessage] = useState("");
  const [stale, setStale] = useState(false);

  // 有回执就清掉已提交的草稿。刷新失败时只提示重新加载，避免按旧进度重复写入。
  async function finish(success: string, warning?: string) {
    const refreshed = (await refreshAfterWrite(project, t)) === "success";
    setStale(!refreshed);
    setMessage([refreshed ? success : t("common:write_refresh_failed"), warning].filter(Boolean).join(" · "));
    return refreshed;
  }

  return { message, setMessage, stale, finish };
}

export function EpisodeSourceView(props: SourceProps) {
  const { episode, items, kind, compare, create, askAgent, allowNavigation } = props;
  const { t } = useTranslation("dashboard");
  const {
    location: { project },
  } = useStudio();
  const metadata = useStudioProject();
  const box = useRef<HTMLTextAreaElement>(null);
  const file = useRef<HTMLInputElement>(null);
  const [base, setBase] = useState<EpisodeSource>();
  const [latest, setLatest] = useState<EpisodeSource>();
  const [text, setText] = useState("");
  const [sourceKind, setKind] = useState<SourceKind>("novel");
  const [selection, select] = useState("");
  const [patch, setPatch] = useState<Replacement>();
  const [busy, setBusy] = useState(false);
  const { message, setMessage, stale, finish } = useSourceFeedback(project);
  const textChanged = !!base && text !== base.text;
  const conflictingText = latest && textChanged && latest.text !== base?.text && latest.text !== text;
  const longPassage = episodeSourceCharCount(selection) > AGENT_PASSAGE_LIMIT;
  const kindChanged = !!base && sourceKind !== base.source_kind;
  const editingText = textChanged || !!patch;
  const dirty = editingText || kindChanged;
  const storyPrice = !base?.text && willGenerateStory(metadata) ? ` · ${t("agent_approval_estimate_unknown")}` : "";

  function load(source: EpisodeSource) {
    setBase(source);
    setText(source.text);
    setKind(source.source_kind);
    setPatch(undefined);
    select("");
    setLatest(undefined);
  }

  // 原文和选段始终基于这次实际读取的内容。其他窗口的推送不能单独推进草稿的修订。
  useEffect(() => {
    let active = true;
    void episodesApi.getEpisodeSource(project, episode).then(
      (source) => {
        if (active) load(source);
      },
      (error) => {
        if (active) setMessage(errMsg(error));
      },
    );
    return () => {
      active = false;
    };
  }, [project, episode, setMessage]);

  // 只有核对区的替换操作可以提交最新修订。普通保存和离开拦截仍使用原基线。
  async function save(reviewed?: EpisodeSource) {
    if (!base || busy || stale || latest !== reviewed || !dirty) return false;
    if (!text.trim()) {
      setMessage(t("episode_workspace_source_blank"));
      return false;
    }
    setMessage("");
    setBusy(true);
    try {
      const saved = await episodesApi.updateEpisodeSource(project, episode, {
        revision: (reviewed ?? base).revision,
        source_kind: kindChanged ? sourceKind : undefined,
        text: textChanged ? text : undefined,
        replacements: patch ? [patch] : undefined,
      });
      load(saved);
      return await finish(t("source_saved"), saved.overview_error);
    } catch (error) {
      setMessage(errMsg(error));
      if (error instanceof ApiRequestError && error.status === 409) {
        setLatest(await episodesApi.getEpisodeSource(project, episode).catch(() => undefined));
      }
      return false;
    } finally {
      setBusy(false);
    }
  }

  useLeaveGuard({
    dirty,
    saving: busy,
    save,
    saveLabel: t("common:save_and_leave") + storyPrice,
    allowNavigation,
    discard: () => base && load(base),
  });

  async function preview(input?: File) {
    if (!input || busy || stale) return;
    if (editingText) {
      setMessage(t("shot_detail_save_first"));
      return;
    }
    setBusy(true);
    try {
      setText((await episodesApi.previewSource(project, input)).text);
      select("");
      setMessage("");
    } catch (error) {
      setMessage(errMsg(error));
    } finally {
      setBusy(false);
    }
  }

  function locate(excerpt: string, start: number) {
    const node = box.current;
    if (!node) return;
    // 先把光标移到目标再聚焦，让浏览器在长原文中滚动到选段。
    node.setSelectionRange(start, start);
    node.focus();
    node.setSelectionRange(start, start + excerpt.length);
    select(excerpt);
    node.scrollIntoView({ block: "nearest" });
  }

  return (
    <fieldset disabled={busy || stale} className="@container min-w-0 space-y-3">
      {message && (
        <p role="status" className="text-sm wrap-anywhere">
          {message}
        </p>
      )}
      {latest && (
        <section className="space-y-2 rounded-lg border p-3">
          <label className="grid gap-1 text-sm">
            {t("source_review")} · {t(latest.source_kind === "novel" ? "source_kind_novel" : "source_kind_screenplay")}
            <Textarea readOnly value={latest.text} />
          </label>
          {conflictingText && <p className="text-sm">{t("source_reconcile")}</p>}
          <div className="flex flex-wrap gap-2">
            {conflictingText ? (
              <Button variant="destructive" disabled={!text.trim()} onClick={() => void save(latest)}>
                {t("source_overwrite")}{storyPrice}
              </Button>
            ) : (
              <Button
                variant="outline"
                onClick={() => {
                  setBase(latest);
                  if (!textChanged) setText(latest.text);
                  if (!kindChanged) setKind(latest.source_kind);
                  select("");
                  setLatest(undefined);
                  setMessage("");
                }}
              >
                {t("source_adopt")}
              </Button>
            )}
            <Button
              variant="ghost"
              onClick={() => {
                load(latest);
                setMessage("");
              }}
            >
              {t("source_discard")}
            </Button>
          </div>
        </section>
      )}
      {base && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <SourceKindSelect
              label={t("source_kind")}
              value={sourceKind}
              onChange={(next) => {
                setKind(next);
                setMessage("");
              }}
            />
            <input
              type="file"
              hidden
              accept={SOURCE_FILE_ACCEPT}
              ref={file}
              onChange={(event) => {
                void preview(event.target.files?.[0]);
                event.target.value = "";
              }}
            />
            <Button variant="outline" disabled={editingText} onClick={() => file.current?.click()}>
              {t("source_import_file")}
            </Button>
            <Button disabled={!dirty || !!latest || !text.trim()} onClick={() => void save()}>
              {t("common:save")}{storyPrice}
            </Button>
            {dirty && (
              <Button
                variant="ghost"
                onClick={() => {
                  load(latest ?? base);
                  setMessage("");
                }}
              >
                {t("common:cancel")}
              </Button>
            )}
          </div>
          {storyPrice && (
            <p className="text-sm text-muted-foreground">{t("source_story")}</p>
          )}
          <div className={compare ? "grid gap-4 @2xl:grid-cols-2" : ""}>
            <div className="min-w-0 space-y-2">
              <label className="grid gap-2 text-sm">
                {t("script_select")}
                <Textarea
                  ref={box}
                  readOnly={!!patch}
                  className="min-h-64 leading-relaxed"
                  value={text}
                  placeholder={t("source_drop") + " · " + SOURCE_FILE_FORMATS_LABEL}
                  onChange={(event) => {
                    setText(event.target.value);
                    select("");
                    setMessage("");
                  }}
                  onDragOver={(event) => event.preventDefault()}
                  onDrop={(event) => {
                    event.preventDefault();
                    void preview(event.dataTransfer.files[0]);
                  }}
                  onSelect={(event) => {
                    const el = event.currentTarget;
                    select(el.value.slice(el.selectionStart, el.selectionEnd));
                  }}
                />
              </label>
              {patch ? (
                <label className="grid gap-2 text-sm">
                  {t("source_replace")} · {patch.old_text}
                  <Textarea
                    value={patch.new_text}
                    onChange={(event) => setPatch({ ...patch, new_text: event.target.value })}
                  />
                </label>
              ) : (
                <div className="flex flex-wrap gap-2">
                  <Button
                    size="sm"
                    disabled={dirty || !selection.trim() || !create}
                    onClick={() => void create?.(selection)}
                  >
                    {t("script_from_source")}
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={dirty || !selection.trim() || longPassage}
                    onClick={() => askAgent(selection)}
                  >
                    {t("script_agent")}
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={dirty || !selection.trim()}
                    onClick={() => setPatch({ old_text: selection, new_text: selection })}
                  >
                    {t("source_replace")}
                  </Button>
                  {longPassage && (
                    <p role="status" className="basis-full text-sm text-muted-foreground">
                      {t("source_agent_limit", { limit: AGENT_PASSAGE_LIMIT })}
                    </p>
                  )}
                </div>
              )}
            </div>
            {compare && (
              <div className="relative max-h-[52dvh] min-w-0 space-y-3 overflow-y-auto">
                {items.map((item) => {
                  const excerpt = (kind === "segments" ? item.novel_text : item.source_text) ?? "";
                  const start = excerpt.trim() ? text.indexOf(excerpt) : -1;
                  const id = identity(item, kind);
                  return (
                    <article key={id} data-shot-id={id} className="space-y-1 border-b pb-3 text-sm wrap-anywhere">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <strong>{id}</strong>
                        {start < 0 || text.indexOf(excerpt, start + 1) !== -1 ? (
                          <span className="text-muted-foreground">{t("source_unlinked")}</span>
                        ) : (
                          <Button size="sm" variant="ghost" onClick={() => locate(excerpt, start)}>
                            {t("source_locate")}
                          </Button>
                        )}
                      </div>
                      <p className="whitespace-pre-wrap">{textFor(item, kind)}</p>
                    </article>
                  );
                })}
              </div>
            )}
          </div>
        </>
      )}
    </fieldset>
  );
}

export function WholeBook() {
  const { t } = useTranslation("dashboard");
  const {
    location: { project },
  } = useStudio();
  const metadata = useStudioProject();
  const planning = useActiveEpisodePlan(project);
  const activePlans = useActiveResourceIds("text_episode_plan", project);
  const planningBusy = EPISODE_PLANNING_SLOTS.some((slot) => activePlans.has(slot));
  const [book, setBook] = useState<WholeSource | null>();
  const [end, setEnd] = useState(0);
  const [draft, setDraft] = useState("");
  const [kind, setKind] = useState<SourceKind>("novel");
  const { message, setMessage, stale, finish } = useSourceFeedback(project);
  const [busy, setBusy] = useState(false);
  const file = useRef<HTMLInputElement>(null);
  const files = metadata?.whole_source_files?.length;
  const position = metadata?.split_position;
  const modelPrice = ` · ${t("agent_approval_estimate_unknown")}`;
  const storyPrice = willGenerateStory(metadata) ? modelPrice : "";
  useEffect(() => {
    if (busy || stale) return;
    let active = true;
    void episodesApi.getWholeSource(project).then(
      (result) => {
        if (active) {
          setBook(result);
          setEnd(0);
        }
      },
      (error) => {
        if (active) setMessage(errMsg(error));
      },
    );
    return () => {
      active = false;
    };
  }, [files, position?.source_file, position?.offset, project, busy, stale, setMessage]);

  async function run(operation: () => Promise<{ message: string; warning?: string } | void>) {
    if (busy || stale) return false;
    setBusy(true);
    setMessage("");
    try {
      const receipt = await operation();
      setBook(undefined);
      setEnd(0);
      return await finish(receipt?.message ?? "", receipt?.warning);
    } catch (error) {
      setMessage(errMsg(error));
      return false;
    } finally {
      setBusy(false);
    }
  }

  function canAddEpisode() {
    if (EPISODE_PLANNING_SLOTS.some((slot) => isResourceBusy("text_episode_plan", project, slot))) {
      setMessage(t("episode_planning_busy"));
      return false;
    }
    return !draft;
  }

  function split(mode: "manual" | "assisted") {
    if (!book || !canAddEpisode()) return;
    void run(async () => {
      if (mode === "manual") {
        await episodesApi.cutEpisode(project, book.revision, Array.from(book.text.slice(0, end)).length);
        return { message: t("source_saved") };
      }
      const { taskIds, deduped } = await enqueueEpisodePlanning(project, null);
      if (!taskIds.length) throw new Error(t("reference_batch_enqueue_none_queued_title"));
      return { message: deduped ? "" : t("source_queued") };
    });
  }

  function upload(input?: File) {
    if (!input && !draft.trim()) return Promise.resolve(false);
    return run(async () => {
      const result = await projectsApi.uploadFile(project, "source", input ?? new File([draft], "book.txt"), null, {
        onConflict: "rename",
        sourceKind: kind,
      });
      if (!result.success) throw new Error(t("errors:upload_failed"));
      setDraft("");
      return { message: t("source_saved"), warning: result.overview_error };
    });
  }

  useLeaveGuard({
    dirty: !!draft,
    saving: busy,
    save: () => upload(),
    saveLabel: t("common:save_and_leave") + storyPrice,
    discard: () => setDraft(""),
  });

  return (
    <fieldset disabled={busy || stale} className="min-w-0 space-y-3">
      {message && (
        <p role="status" className="text-sm wrap-anywhere">
          {message}
        </p>
      )}
      <Button
        variant="outline"
        disabled={!!draft || planningBusy}
        onClick={() => {
          if (!canAddEpisode()) return;
          void run(async () => {
            await episodesApi.createEpisode(project, {});
          });
        }}
      >
        {t("source_new")}
      </Button>
      {book ? (
        <>
          <label className="grid gap-2 text-sm wrap-anywhere">
            <strong>
              {book.source_file} · {book.offset}
            </strong>
            {t("source_tail")}
            <Textarea
              readOnly
              className="min-h-56 leading-relaxed"
              value={book.text}
              onSelect={(event) => setEnd(event.currentTarget.selectionEnd)}
            />
          </label>
          <div className="flex flex-wrap gap-2">
            <Button disabled={!end || !!draft || planningBusy} onClick={() => split("manual")}>
              {t("source_cut")}
            </Button>
            {planning ? (
              <Button
                variant="outline"
                onClick={() =>
                  void run(async () => {
                    await episodesApi.stopEpisodePlanning(project);
                  })
                }
              >
                {t("episode_planning_stop")}
              </Button>
            ) : (
              <Button variant="outline" disabled={!!draft || planningBusy} onClick={() => split("assisted")}>
                {t("source_assist")}{modelPrice}
              </Button>
            )}
          </div>
        </>
      ) : (
        book === null && !!files && <p>{t("source_done")}</p>
      )}
      <details open={!files} className="space-y-3 border-t pt-3">
        <summary className="cursor-pointer font-medium">{t("source_append")}</summary>
        {storyPrice && <p className="text-sm text-muted-foreground">{t("source_story")}</p>}
        <div className="flex flex-wrap items-center gap-2">
          <SourceKindSelect label={t("source_kind")} value={kind} onChange={setKind} />
          <input
            hidden
            type="file"
            ref={file}
            accept={SOURCE_FILE_ACCEPT}
            onChange={(event) => {
              void upload(event.target.files?.[0]);
              event.target.value = "";
            }}
          />
          <Button variant="outline" disabled={!!draft} onClick={() => file.current?.click()}>
            {t("source_import_file")}{storyPrice}
          </Button>
          <Button disabled={!draft.trim()} onClick={() => void upload()}>
            {t("source_append")}{storyPrice}
          </Button>
        </div>
        <Textarea
          aria-label={t("source_append")}
          placeholder={t("source_drop") + storyPrice + " · " + SOURCE_FILE_FORMATS_LABEL}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onDragOver={(event) => event.preventDefault()}
          onDrop={(event) => {
            event.preventDefault();
            const input = event.dataTransfer.files[0];
            if (!input || busy || stale) return;
            if (draft) setMessage(t("shot_detail_save_first"));
            else void upload(input);
          }}
        />
      </details>
    </fieldset>
  );
}
