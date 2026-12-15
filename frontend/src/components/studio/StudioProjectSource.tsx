import { lazy, Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { BookCheck, BookOpen, ChevronRight, FileText, Plus, Scissors, Sparkles, Upload } from "lucide-react";
import { enqueueEpisodePlanning, EPISODE_PLANNING_SLOTS } from "@/actions/generation";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { episodesApi } from "@/api/episodes";
import { projectsApi } from "@/api/projects";
import { useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import type { EpisodeMeta } from "@/types";
import type { SourceKind, WholeSource } from "@/types/projects/episodes-view";
import { useAppStore } from "@/stores/app-store";
import { isResourceBusy, useActiveEpisodePlan, useActiveResourceIds } from "@/stores/tasks-store";
import { errMsg } from "@/utils/async";
import { episodeSourceCharCount } from "@/utils/tasks/text-task-progress";
import { SOURCE_FILE_ACCEPT, SOURCE_FILE_EXTENSIONS, SOURCE_FILE_FORMATS_LABEL } from "@/utils/projects/source-files";

import { useStudio, useStudioProject } from "./studio-context";
import { SourcePaperReader } from "./script/SourcePaperReader";
import { SourceKindSelect } from "./script/SourceKindSelect";
import { linkParagraphs } from "./script/manuscript";
import { useSourceFeedback, willGenerateStory } from "./script/useEpisodeSource";
import { EpisodeActions, NewEpisode } from "./EpisodeActions";
import { switchEpisode } from "./studio-location";
import { STORY_FIELDS, storySetting } from "../pages/project-settings/project-settings-form";

const SourceImportDialog = lazy(() => import("./script/SourceImportDialog"));

function WholeBook() {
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
  const [searchTarget, setSearchTarget] = useState<HTMLDivElement | null>(null);
  const [appending, setAppending] = useState(false);
  const [dragging, setDragging] = useState(false);
  const length = useMemo(() => book && end ? episodeSourceCharCount(book.text.slice(0, end)) : 0, [book, end]);
  const files = metadata?.whole_source_files?.length ?? 0;
  const importing = !files || appending || !!draft;
  const position = metadata?.split_position;
  const [confirm, setConfirm] = useState(false);
  const modelPrice = ` · ${t("agent_approval_estimate_unknown")}`;
  const storyPrice = willGenerateStory(metadata) ? modelPrice : "";
  useEffect(() => {
    if (busy || stale) return;
    let active = true;
    void episodesApi.getWholeSource(project).then(
      (result) => {
        if (active) {
          setBook(result);
          setConfirm(false);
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
      const refreshed = await finish("", receipt?.warning);
      if (refreshed && receipt?.message) useAppStore.getState().pushToast(receipt.message, "success");
      return refreshed;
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
        await episodesApi.cutEpisode(project, book.revision, length);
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
      setAppending(false);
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

  function receive(input?: File) {
    if (!input || busy || stale) return;
    if (draft) setMessage(t("shot_detail_save_first"));
    else if (!SOURCE_FILE_EXTENSIONS.some(ext => input.name.toLowerCase().endsWith(ext))) {
      setMessage(t("studio_new_source_unsupported", { formats: SOURCE_FILE_FORMATS_LABEL }));
    } else {
      setIncoming(input);
    }
  }

  const filename = (book?.source_file ?? metadata?.whole_source_files?.at(-1)?.source_file)?.split("/").pop();
  const appendLabel = t(files ? "source_append" : "source_import");
  return (
    <fieldset disabled={busy || stale}
      className="@container/desk flex min-h-0 min-w-0 flex-col @[52rem]/source:flex-1"
      onDragOver={event => {
        event.preventDefault();
        if (event.dataTransfer.types.includes("Files")) setDragging(true);
      }}
      onDragLeave={event => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false);
      }}
      onDrop={event => {
        event.preventDefault();
        setDragging(false);
        receive(event.dataTransfer.files[0]);
      }}>
      {incoming && <Suspense><SourceImportDialog file={incoming} price={storyPrice}
        title={appendLabel} confirm={() => void upload(incoming)} close={() => setIncoming(undefined)} /></Suspense>}
      <header className="flex h-[48px] shrink-0 items-center gap-2 border-b px-5">
        <BookOpen className="size-4 shrink-0 text-muted-foreground" />
        <h2 className="min-w-0 truncate text-sm font-semibold" title={filename}>
          {filename ?? t("source_whole")}
        </h2>
        {book && <span className="max-w-1/4 shrink-0 truncate text-xs text-muted-foreground tabular-nums @max-[26rem]/desk:sr-only">
          {t("source_offset", { offset: book.offset })}
        </span>}
        {book && <div ref={setSearchTarget} hidden={importing}
          className="ml-auto w-32 max-w-[65%] shrink-0 focus-within:w-52 has-[output]:w-52 @min-[38rem]/desk:w-48" />}
        {!!files && <Button variant="outline" size="sm" className={book && !importing ? "" : "ml-auto"}
          aria-expanded={importing} title={importing ? undefined : appendLabel}
          aria-label={importing ? t("common:cancel") : appendLabel}
          onClick={() => { setDraft(""); setAppending(!importing); setConfirm(false); }}>
          {importing ? t("common:cancel") : <><Plus /><span className="hidden @min-[33rem]/desk:inline">{t("source_append")}</span></>}
        </Button>}
      </header>
      {message && <p role="status" className="max-h-24 shrink-0 overflow-y-auto px-5 pt-2 text-sm wrap-anywhere">{message}</p>}
      {importing ? (
        <div className="flex min-h-0 flex-1 overflow-y-auto px-5 py-7">
          <div className="m-auto w-full max-w-[36rem] space-y-4">
            <SourceKindSelect value={kind} onChange={setKind} />
            <input hidden type="file" ref={file} accept={SOURCE_FILE_ACCEPT}
              onChange={event => { receive(event.target.files?.[0]); event.target.value = ""; }} />
            <button type="button" disabled={!!draft} aria-label={t("studio_new_source_pick")} data-dragging={dragging}
              className="flex w-full cursor-pointer flex-col items-center gap-1.5 rounded-xl border border-dashed border-input py-7 text-sm font-medium transition-colors hover:border-primary hover:bg-primary/5 disabled:opacity-50 data-[dragging=true]:border-primary data-[dragging=true]:bg-primary/5"
              onClick={() => file.current?.click()}>
              <Upload className="mb-1 size-5 text-primary" />
              {t("studio_new_source_pick")}
              <span className="text-xs font-normal text-muted-foreground">{SOURCE_FILE_FORMATS_LABEL}</span>
            </button>
            <Textarea aria-label={appendLabel} placeholder={t("source_drop")}
              className="min-h-36 leading-relaxed placeholder:text-muted-foreground" value={draft} onChange={event => setDraft(event.target.value)} />
            <div className="flex flex-wrap items-center gap-3">
              <div className="min-w-44 flex-1 space-y-1 text-xs leading-relaxed text-muted-foreground">
                {storyPrice && <p>{t("source_story")}{storyPrice}</p>}
                <p>{t(files ? "source_independent" : "source_single")}</p>
              </div>
              <Button disabled={!draft.trim()} onClick={() => void upload()}>{appendLabel}</Button>
            </div>
          </div>
        </div>
      ) : book === null ? (
        <div className="m-auto flex flex-col items-center gap-4 py-12">
          <BookCheck className="size-7 text-primary" />
          <h3 className="text-base font-semibold">{t("source_done")}</h3>
          <Button variant="outline" onClick={() => setAppending(true)}><Plus />{t("source_continue")}</Button>
        </div>
      ) : !book && !message && <div aria-busy className="mx-8 my-7 h-24 rounded-xl bg-muted" />}
      {book && <div hidden={importing} data-dragging={dragging}
        className="max-h-[58vh] min-h-0 flex-1 overflow-y-auto px-5 py-7 data-[dragging=true]:bg-primary/5 @min-[32rem]/desk:px-8 @[52rem]/source:max-h-none">
        <SourcePaperReader text={book.text} paragraphs={paragraphs} searchTarget={searchTarget}
          cutEnd={end} onSelect={(_, offset) => setEnd(offset)} />
      </div>}
      {book && !importing && (
        <footer className="flex shrink-0 flex-wrap items-center gap-2.5 border-t bg-card/95 px-5 py-3">
          {confirm && !planning ? <>
            <p role="alert" className="min-w-44 flex-1 text-sm">{t("source_assist_scope")}{modelPrice}</p>
            <Button variant="ghost" onClick={() => setConfirm(false)}>{t("common:cancel")}</Button>
            <Button disabled={planningBusy} onClick={() => { setConfirm(false); split("assisted"); }}>{t("common:confirm")}</Button>
          </> : <>
            <p role="status" className="min-w-40 flex-1 text-xs leading-relaxed text-muted-foreground">
              {end ? <span className="inline-flex items-center gap-1.5 font-medium text-primary tabular-nums">
                <Scissors className="size-4" />{t("source_selected", { length })}
              </span> : t("source_tail")}
            </p>
            <div className="ml-auto flex flex-wrap justify-end gap-2.5">
              {planning ? (
                <Button variant="outline" onClick={() => void run(async () => { await episodesApi.stopEpisodePlanning(project); })}>
                  {t("source_stop")}
                </Button>
              ) : <Button variant="outline" disabled={planningBusy} onClick={() => setConfirm(true)}>
                <Sparkles />{t("source_assist")}
              </Button>}
              <Button disabled={!end || planningBusy} onClick={() => split("manual")}>{t("source_cut")}</Button>
            </div>
          </>}
        </footer>
      )}
    </fieldset>
  );
}

function StoryOverview() {
  const { t } = useTranslation("dashboard");
  const { location: { project } } = useStudio();
  const overview = storySetting(useStudioProject()?.overview);
  const [edit, setEdit] = useState<{ base: typeof overview; draft: typeof overview }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const changed = STORY_FIELDS.filter(field => edit && edit.draft[field].trim() !== edit.base[field]);
  function discard() { setEdit(undefined); setError(""); }
  async function save() {
    if (!edit || busy) return false;
    setBusy(true);
    try {
      await episodesApi.updateOverview(project,
        Object.fromEntries(changed.map(field => [field, edit.draft[field].trim()])),
        Object.fromEntries(changed.map(field => [field, edit.base[field]])));
      discard();
      return await refreshAfterWrite(project, t) === "success";
    } catch (e) {
      setError(errMsg(e));
      return false;
    } finally { setBusy(false); }
  }
  useLeaveGuard({ dirty: !!changed.length, saving: busy, save, discard });
  return <section className="space-y-3 border-t pt-5 text-sm">
    <header className="flex items-center justify-between">
      <h2 className="font-semibold">{t("project_settings_story_title")}</h2>
      {!edit && <Button variant="ghost" size="xs" onClick={() => setEdit({ base: overview, draft: overview })}>
        {t("common:edit")}
      </Button>}
    </header>
    {edit ? <fieldset disabled={busy} className="space-y-3">
      {STORY_FIELDS.map(field => <label key={field} className="grid gap-1.5">
        <span className="text-xs text-muted-foreground">{t(field)}</span>
        <Textarea className={field === "synopsis" ? "min-h-24" : "min-h-9"} rows={field === "synopsis" ? 4 : 1}
          value={edit.draft[field]} onChange={e => setEdit({ ...edit, draft: { ...edit.draft, [field]: e.target.value } })} />
      </label>)}
      {error && <p role="alert" className="text-warn">{error}</p>}
      <div className="flex justify-end gap-1">
        <Button variant="ghost" size="sm" onClick={discard}>{t("common:cancel")}</Button>
        <Button size="sm" disabled={!changed.length} onClick={() => void save()}>{t("common:save")}</Button>
      </div>
    </fieldset> : <>
      {overview.synopsis && <Synopsis text={overview.synopsis} />}
      {!STORY_FIELDS.some(field => overview[field]) && <p className="text-muted-foreground">{t("source_empty_story")}</p>}
      <dl className="space-y-2">
        {STORY_FIELDS.filter(field => field !== "synopsis" && overview[field]).map(field =>
          <div key={field} className="flex gap-3 text-xs leading-relaxed">
            <dt className="shrink-0 text-muted-foreground">{t(field)}</dt>
            <dd className="whitespace-pre-wrap wrap-anywhere">{overview[field]}</dd>
          </div>)}
      </dl>
    </>}
  </section>;
}

function Synopsis({ text }: { text: string }) {
  const { t } = useTranslation("dashboard");
  const [expanded, setExpanded] = useState(false);
  const [overflow, setOverflow] = useState(false);
  const ref = useRef<HTMLParagraphElement>(null);
  useLayoutEffect(() => {
    const node = ref.current!;
    const observer = new ResizeObserver(() => setOverflow(node.scrollHeight > node.clientHeight));
    observer.observe(node);
    return () => observer.disconnect();
  }, [text]);
  return <div>
    <p ref={ref} data-expanded={expanded}
      className="leading-7 whitespace-pre-wrap wrap-anywhere data-[expanded=false]:line-clamp-4">{text}</p>
    {(expanded || overflow) && <Button size="xs" variant="ghost" className="mt-1 text-primary" aria-expanded={expanded}
      onClick={() => setExpanded(!expanded)}>{t(expanded ? "source_collapse" : "source_expand")}</Button>}
  </div>;
}

function Progress({ label, progress }: { label: string; progress: EpisodeMeta["storyboards"] }) {
  const { available = 0, total = 0 } = progress ?? {};
  return <span className="grid min-w-0 flex-1 gap-1.5">
    <span className="flex flex-wrap justify-between gap-x-1 wrap-anywhere">{label} <span>{available}/{total}</span></span>
    <span className="h-0.5 overflow-hidden rounded-full bg-foreground/10">
      <span className="block h-full bg-primary" style={{ width: total ? `${available / total * 100}%` : 0 }} />
    </span>
  </span>;
}

function EpisodeLedger({ episodes }: { episodes: EpisodeMeta[] }) {
  const { t } = useTranslation("dashboard");
  const { go, location } = useStudio();
  if (!episodes.length) return <p className="rounded-xl border border-dashed p-4 text-sm leading-relaxed text-muted-foreground">
    {t("source_empty_episodes")}
  </p>;
  return <ol className="space-y-2.5">
    {episodes.map((ep, index) => (
      <li key={ep.episode} className="group relative rounded-xl border border-border/70 bg-card transition-[border-color,box-shadow,background-color] duration-150 motion-reduce:transition-none hover:border-primary/40 hover:shadow-xs focus-within:border-primary/40">
        <button className="block w-full cursor-pointer rounded-xl px-3.5 py-3 text-left focus-visible:ring-2 focus-visible:ring-ring"
          onClick={() => go(switchEpisode(location, ep.episode))}>
          <span className="flex items-center gap-2.5">
            <span aria-hidden className="rounded-md bg-muted px-1.5 py-1 font-mono text-xs font-medium tabular-nums">
              {String(ep.episode).padStart(2, "0")}
            </span>
            {ep.title && <span className="sr-only">{t("studio_episode_number", { episode: ep.episode })}</span>}
            <span className="min-w-0 flex-1 truncate pr-7 text-sm font-semibold">
              {ep.title || t("studio_episode_number", { episode: ep.episode })}
            </span>
            <ChevronRight className="size-4 shrink-0 text-muted-foreground group-hover:text-primary" />
          </span>
          <span className="mt-3 flex items-center gap-3 text-xs text-muted-foreground tabular-nums">
            <span className="flex max-w-1/3 flex-wrap items-center gap-x-2 gap-y-1">
              <span className="inline-flex items-center gap-1.5">
                <span className={`size-1.5 shrink-0 rounded-full ${!ep.status || ep.status === "draft" ? "bg-muted-foreground" : "bg-primary"}`} />
                {t(`episode_status_label_${ep.status ?? "draft"}`)}
              </span>
              <span>{t("source_shots", { count: ep.item_count ?? 0 })}</span>
            </span>
            <Progress label={t("storyboard")} progress={ep.storyboards} />
            <Progress label={t("video")} progress={ep.videos} />
          </span>
        </button>
        <div className="absolute top-3 right-9 flex">
          <EpisodeActions episodes={episodes} index={index} />
        </div>
      </li>
    ))}
  </ol>;
}

export default function StudioProjectSource() {
  const { t } = useTranslation("dashboard");
  const project = useStudioProject();
  if (!project || project.content_mode === "ad") return null;
  const { episodes, whole_source_files: files = [] } = project;
  return <div className="flex min-h-full min-w-0 flex-col @[52rem]/source:h-full @[52rem]/source:min-h-0 @[52rem]/source:flex-row">
    <WholeBook />
    <aside className="flex min-h-0 shrink-0 flex-col border-t bg-muted/20 @[52rem]/source:w-[23rem] @[52rem]/source:border-t-0 @[52rem]/source:border-l @[70rem]/source:w-[25rem]">
      <header className="flex h-[48px] shrink-0 items-center justify-between border-b px-4">
        <h2 className="flex items-center gap-2 text-sm font-semibold">
          {t("studio_episodes")}
          <span className="rounded-full bg-muted px-2 py-0.5 text-xs font-medium text-muted-foreground tabular-nums">{episodes.length}</span>
        </h2>
        <NewEpisode />
      </header>
      <div className="min-h-0 flex-1 space-y-6 overflow-y-auto p-4">
        <EpisodeLedger episodes={episodes} />
        <StoryOverview />
        {!!files.length && <section className="space-y-3 border-t pt-5">
          <h2 className="text-sm font-semibold">{t("source_files")}</h2>
          <ul className="space-y-2 text-sm text-muted-foreground">
            {files.map(({ source_file }) => <li key={source_file} className="flex items-center gap-2 wrap-anywhere">
              <FileText className="size-4 shrink-0" />{source_file.split("/").pop()}
            </li>)}
          </ul>
        </section>}
      </div>
    </aside>
  </div>;
}
