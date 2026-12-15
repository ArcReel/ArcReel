import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { enqueueEpisodePlanning, EPISODE_PLANNING_SLOTS } from "@/actions/generation";
import { episodesApi } from "@/api/episodes";
import { projectsApi } from "@/api/projects";
import { useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import type { SourceKind, WholeSource } from "@/types/projects/episodes-view";
import { isResourceBusy, useActiveEpisodePlan, useActiveResourceIds } from "@/stores/tasks-store";
import { errMsg } from "@/utils/async";
import { SOURCE_FILE_ACCEPT, SOURCE_FILE_FORMATS_LABEL } from "@/utils/projects/source-files";
import { episodeSourceCharCount } from "@/utils/tasks/text-task-progress";
import { useStudio, useStudioProject } from "../studio-context";

import { useScript } from "./useScriptManuscript";
import { SourcePaperReader } from "./SourcePaperReader";
import { SourceKindSelect } from "./SourceKindSelect";
import { linkParagraphs } from "./manuscript";
import { useEpisodeSource, useSourceFeedback, willGenerateStory } from "./useEpisodeSource";
import { ShotPresence } from "../shots/ShotPresence";

const SourceImportDialog = lazy(() => import("./SourceImportDialog"));
const AGENT_PASSAGE_LIMIT = 500;

export default function EpisodeSourceView() {
  const { t } = useTranslation("dashboard");
  const { episode, items, at, begin, askAgent, canEdit, draft, paragraphs, focusShot, passage } = useScript();
  const { base, latest, setBase, setLatest, text, setText, sourceKind, setKind, selection, select,
    patch, setPatch, busy, message, setMessage, stale, dirty, textChanged, kindChanged, editingText,
    conflictingText, storyPrice, save, load, preview } = useEpisodeSource();
  const [editing, setEditing] = useState(false);
  const [incoming, setIncoming] = useState<File>();
  const file = useRef<HTMLInputElement>(null);
  const longPassage = episodeSourceCharCount(selection) > AGENT_PASSAGE_LIMIT;
  const edit = editing || !text || textChanged;
  function receive(input?: File) {
    if (editingText) setMessage(t("shot_detail_save_first"));
    else if (!busy && !stale && !draft) setIncoming(input);
  }
  return (
    <fieldset disabled={busy || stale || !!draft} className="@container min-h-full min-w-0 space-y-3 p-4"
      onDragOver={e => e.preventDefault()} onDrop={e => { e.preventDefault(); receive(e.dataTransfer.files[0]); }}>
      {incoming && <Suspense><SourceImportDialog file={incoming} episode={episode} price={storyPrice}
        confirm={() => void preview(incoming)} close={() => setIncoming(undefined)} /></Suspense>}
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
      {!base && !message && (
        <div className="paper space-y-4 opacity-50" aria-busy="true">
          <div className="h-4 w-4/5 rounded bg-muted" />
          <div className="h-4 w-11/12 rounded bg-muted" />
          <div className="h-4 w-3/4 rounded bg-muted" />
        </div>
      )}
      {base && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <SourceKindSelect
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
                receive(event.target.files?.[0]);
                event.target.value = "";
              }}
            />
            <Button variant="outline" disabled={editingText} onClick={() => file.current?.click()}>
              {t("source_import_file")}
            </Button>
            {base.text && !editingText && <Button size="sm" variant="ghost" onClick={() => { setEditing(!editing); select(""); }}>
              {t(editing ? "source_read" : "source_edit")}
            </Button>}
            <Button disabled={!dirty || !!latest || !text.trim()} onClick={() => { setEditing(false); void save(); }}>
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

          <p className="text-xs text-muted-foreground">{t("script_select")}</p>
          {edit ? <Textarea className="min-h-64 leading-relaxed" aria-label={t("source_episode")} readOnly={!!patch}
            value={text} placeholder={t("source_drop") + " · " + SOURCE_FILE_FORMATS_LABEL}
            onChange={event => { setText(event.target.value); select(""); setMessage(""); }}
            onSelect={event => {
              const el = event.currentTarget;
              select(el.value.slice(el.selectionStart, el.selectionEnd));
            }} /> : <SourcePaperReader text={text} paragraphs={paragraphs} focusShot={focusShot} passage={passage}
              onSelect={value => select(value)} />}
          {patch ? <label className="grid gap-2 text-sm">
            {t("source_replace")} · {patch.old_text}
            <Textarea value={patch.new_text} onChange={event => setPatch({ ...patch, new_text: event.target.value })}/>
          </label> : <ShotPresence className="shot-status sticky bottom-2">
            {!!selection.trim() && <div className="glass-surface flex flex-wrap gap-1.5 rounded-xl p-2">
              {dirty && <p className="basis-full text-xs">{t("shot_detail_save_first")}</p>}
              {longPassage && <p className="basis-full text-xs">{t("source_agent_limit", { limit: AGENT_PASSAGE_LIMIT })}</p>}
              <Button size="sm" disabled={dirty || !canEdit} onClick={() => void begin(at(items.length - 1), selection)}>
                {t(items.length ? "script_from_source" : "script_from_first")}
              </Button>
              <Button size="sm" variant="outline" disabled={dirty || longPassage} onClick={() => askAgent(selection)}>{t("source_send")}</Button>
              <Button size="sm" variant="ghost" disabled={dirty} onClick={() => setPatch({ old_text: selection, new_text: selection })}>{t("source_replace")}</Button>
            </div>}
          </ShotPresence>}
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
  const [incoming, setIncoming] = useState<File>();
  const [book, setBook] = useState<WholeSource | null>();
  const paragraphs = useMemo(() => linkParagraphs(book?.text ?? "", [], "segments"), [book]);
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
    <fieldset disabled={busy || stale} className="min-w-0 space-y-3"
      onDragOver={e => e.preventDefault()} onDrop={e => {
        e.preventDefault();
        if (draft) setMessage(t("shot_detail_save_first"));
        else if (!busy && !stale) setIncoming(e.dataTransfer.files[0]);
      }}>
      {incoming && <Suspense><SourceImportDialog file={incoming} price={storyPrice}
        confirm={() => void upload(incoming)} close={() => setIncoming(undefined)} /></Suspense>}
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
          <h3 className="font-semibold wrap-anywhere">{book.source_file} · {book.offset}</h3>
          <p className="text-xs text-muted-foreground">{t("source_tail")}</p>
          <SourcePaperReader text={book.text} paragraphs={paragraphs} onSelect={(_, offset) => setEnd(offset)} />
          <div className="glass-surface sticky bottom-1 flex flex-wrap gap-2 rounded-xl p-2">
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
          <SourceKindSelect value={kind} onChange={setKind} />
          <input
            hidden
            type="file"
            ref={file}
            accept={SOURCE_FILE_ACCEPT}
            onChange={(event) => {
              setIncoming(event.target.files?.[0]);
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
        />
      </details>
    </fieldset>
  );
}
