import { type ReactNode, lazy, memo, Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { BookCheck, BookOpen, FileText, Scissors, Sparkles, Upload } from "lucide-react";
import { enqueueEpisodePlanning, EPISODE_PLANNING_SLOTS } from "@/actions/generation";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { episodesApi } from "@/api/episodes";
import { projectsApi } from "@/api/projects";
import { useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import type { EpisodeMeta, ProjectData } from "@/types";
import type { SourceKind, WholeSource } from "@/types/projects/episodes-view";
import { useAppStore } from "@/stores/app-store";
import { isResourceBusy, useActiveEpisodePlan, useActiveResourceIds } from "@/stores/tasks-store";
import { episodeDisplayName } from "@/utils/episode-display";
import { errMsg } from "@/utils/async";
import { episodeSourceCharCount } from "@/utils/tasks/text-task-progress";
import { SOURCE_FILE_EXTENSIONS, SOURCE_FILE_FORMATS_LABEL } from "@/utils/projects/source-files";

import { isSourceWelcome, useStudio, useStudioProject } from "./studio-context";
import { SourcePaperReader } from "./script/SourcePaperReader";
import { SourceIntake } from "./SourceIntake";
import { SourceDeskSkeleton, InspectorSkeleton } from "./shared/StudioSkeleton";
import { linkParagraphs } from "./script/manuscript";
import { useSourceFeedback, willGenerateStory } from "./script/useEpisodeSource";
import { EpisodeActions } from "./EpisodeActions";
import { isSessionChange, switchEpisode } from "./studio-location";
import { STORY_FIELDS, storySetting } from "./settings/model/project-settings-form";

const SourceImportDialog = lazy(() => import("./script/SourceImportDialog"));

const StudioProjectSource = memo(function StudioProjectSource({ metadata, story }: {
  metadata: ProjectData;
  story: ReturnType<typeof useStoryEditor> | null;
}) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const { project } = location;
  const planning = useActiveEpisodePlan(project);
  const activePlans = useActiveResourceIds("text_episode_plan", project);
  const planningBusy = EPISODE_PLANNING_SLOTS.some((slot) => activePlans.has(slot));
  const [incoming, setIncoming] = useState<File>();
  const [readError, setReadError] = useState("");
  const [retry, setRetry] = useState(0);
  const [book, setBook] = useState<WholeSource | null>();
  const paragraphs = useMemo(() => linkParagraphs(book?.text ?? "", [], "segments"), [book]);
  const [end, setEnd] = useState(0);
  const [draft, setDraft] = useState("");
  const [kind, setKind] = useState<SourceKind>("novel");
  const { message, setMessage, stale, finish } = useSourceFeedback(project);
  const [busy, setBusy] = useState(false);
  const [searchTarget, setSearchTarget] = useState<HTMLDivElement | null>(null);
  const [showImport, setShowImport] = useState(false);
  const [dragging, setDragging] = useState(false);
  const length = useMemo(() => book && end ? episodeSourceCharCount(book.text.slice(0, end)) : 0, [book, end]);
  const remaining = useMemo(() => book ? episodeSourceCharCount(book.text) : 0, [book]);
  const next = metadata.episodes.length + 1;
  const files = metadata.whole_source_files?.length ?? 0;
  const first = story !== null;
  const importing = !files || showImport || !!draft;
  const position = metadata.split_position;
  const [confirm, setConfirm] = useState(false);
  const modelPrice = ` · ${t("agent_approval_estimate_unknown")}`;
  // null 表示不生成故事设定，空串表示尚无报价。
  const storyPrice: string | null = willGenerateStory(metadata) ? "" : null;
  useEffect(() => {
    if (busy || stale) return;
    let active = true;
    void episodesApi.getWholeSource(project).then(
      (result) => {
        if (active) {
          setReadError("");
          setBook(result);
          setConfirm(false);
          setEnd(0);
        }
      },
      (error) => {
        if (active) setReadError(errMsg(error));
      },
    );
    return () => {
      active = false;
    };
  }, [files, position?.source_file, position?.offset, project, busy, stale, retry]);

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
      if (!taskIds.length) throw new Error(t("source_assist_failed"));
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
      setIncoming(undefined);
      setDraft("");
      setShowImport(false);
      return { message: t("source_saved"), warning: result.overview_error };
    });
  }

  useLeaveGuard({
    allowNavigation: to => isSessionChange(location, to),
    dirty: !!draft,
    saving: busy,
    save: () => upload(),
    saveLabel: t("common:save_and_leave") + (storyPrice ?? ""),
    discard: () => setDraft(""),
  });

  function receive(input?: File) {
    if (!input || busy || stale || draft) return;
    if (!SOURCE_FILE_EXTENSIONS.some(ext => input.name.toLowerCase().endsWith(ext))) {
      setMessage(t("studio_new_source_unsupported", { formats: SOURCE_FILE_FORMATS_LABEL }));
    } else {
      setIncoming(input);
    }
  }

  const filename = (book?.source_file ?? metadata.whole_source_files?.at(-1)?.source_file)?.split("/").pop();
  const importLabel = t("source_import");
  if (!importing && book === undefined && !message && !readError) return <SourceDeskSkeleton />;
  return (
    <fieldset disabled={busy || stale}
      className="@container/desk flex min-h-0 min-w-0 flex-1 flex-col"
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
        title={importLabel} confirm={() => void upload(incoming)} close={() => setIncoming(undefined)} /></Suspense>}
      {!first && <header className="flex min-h-[48px] shrink-0 flex-wrap items-center gap-2 border-b px-3 py-1">
        <div className="flex min-w-0 flex-[1_1_13rem] items-center gap-2">
          <BookOpen className="size-4 shrink-0 text-muted-foreground" />
          <h2 className="min-w-0 truncate text-sm font-semibold" title={filename}>
            {filename ?? t("studio_source")}
          </h2>
          {book && <span className="shrink-0 text-xs text-muted-foreground tabular-nums">
            {t("source_remaining", { length: remaining })}
          </span>}
        </div>
        {book && <div ref={setSearchTarget} hidden={importing}
          className="ml-auto w-32 max-w-full shrink-0 has-[output]:w-48 @min-[40rem]/desk:w-48 @min-[40rem]/desk:has-[output]:w-56" />}
        {!!files && book !== null && !importing && <Button variant="outline" size="sm" aria-label={importLabel} title={importLabel}
          onClick={() => { setShowImport(true); setConfirm(false); }}>
          <Upload /><span className="@max-[34rem]/desk:hidden">{importLabel}</span>
        </Button>}
      </header>}
      {readError && <div role="alert" className="flex items-center gap-2 px-5 pt-2 text-sm wrap-anywhere">
        {readError}
        <Button size="sm" variant="outline" onClick={() => { setReadError(""); setRetry(n => n + 1); }}>
          {t("common:retry")}
        </Button>
      </div>}
      {message && <p role="status" className="max-h-24 shrink-0 overflow-y-auto px-5 pt-2 text-sm wrap-anywhere">{message}</p>}
      {importing ? (
        <>
          <SourceIntake adding={!!files} welcome={story && {
            story: <StoryOverview {...story} welcome autoAnalyze={storyPrice !== null} />,
            storyPrice,
            onImport: () => void upload(),
          }}
            draft={draft} setDraft={setDraft}
            kind={kind} setKind={setKind} dragging={dragging} receive={receive} />
          {!first && <footer className="flex shrink-0 flex-wrap items-center gap-2 border-t px-4 py-3">
            {storyPrice !== null && <p className="min-w-0 flex-[1_1_14rem] text-xs leading-relaxed text-muted-foreground">
              {t("source_story")}{storyPrice}
            </p>}
            <div className="ml-auto flex flex-wrap justify-end gap-2">
              {!!files && <Button variant="ghost" onClick={() => {
                setDraft("");
                setShowImport(false);
                if (book !== undefined) setMessage("");
              }}>{t("common:cancel")}</Button>}
              <Button disabled={!draft.trim()} onClick={() => void upload()}>{importLabel}</Button>
            </div>
          </footer>}
        </>
      ) : book === null ? (
        <div className="sb-source-page m-auto flex flex-col items-center gap-4 py-12">
          <BookCheck className="size-7 text-primary" />
          <h3 className="text-base font-semibold">{t("source_done")}</h3>
          <Button variant="outline" onClick={() => setShowImport(true)}><Upload />{importLabel}</Button>
        </div>
      ) : null}
      {book && <div hidden={importing} data-dragging={dragging}
        className="sb-source-page min-h-0 flex-1 overflow-y-auto px-5 py-7 data-[dragging=true]:bg-primary/5 @min-[32rem]/desk:px-8">
        <SourcePaperReader text={book.text} paragraphs={paragraphs} searchTarget={searchTarget}
          cutEnd={end} onSelect={(_, offset) => setEnd(offset)} />
      </div>}
      {book && !importing && (
        <footer className="flex shrink-0 flex-wrap items-center gap-2 border-t px-4 py-3">
          {confirm && !planning ? <>
            <p role="alert" className="min-w-0 flex-[1_1_14rem] text-sm">{t("source_assist_scope")}{modelPrice}</p>
            <Button variant="ghost" onClick={() => setConfirm(false)}>{t("common:cancel")}</Button>
            <Button disabled={planningBusy} onClick={() => { setConfirm(false); split("assisted"); }}>{t("common:confirm")}</Button>
          </> : <>
            <p role="status" className="min-w-0 flex-[1_1_13rem] text-xs leading-relaxed text-muted-foreground">
              {end ? <span className="inline-flex items-center gap-1.5 font-medium text-primary tabular-nums">
                <Scissors className="size-4" />{t("source_selected", { length })}
              </span> : t("source_tail")}
            </p>
            <div className="ml-auto flex flex-wrap justify-end gap-2">
              {planning ? (
                <Button variant="outline" onClick={() => void run(async () => { await episodesApi.stopEpisodePlanning(project); })}>
                  {t("source_stop")}
                </Button>
              ) : <Button variant="outline" disabled={planningBusy} onClick={() => setConfirm(true)}>
                <Sparkles />{t("source_assist")}
              </Button>}
              <Button disabled={!end || planningBusy} onClick={() => split("manual")}>{t("source_cut", { next })}</Button>
            </div>
          </>}
        </footer>
      )}
    </fieldset>
  );
});

function useStoryEditor(saved: ProjectData["overview"]) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const { project } = location;
  const overview = storySetting(saved);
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
  useLeaveGuard({ dirty: !!changed.length, saving: busy, save, discard, allowNavigation: to => isSessionChange(location, to) });
  return { overview, edit, setEdit, busy, error, changed, discard, save };
}

function StoryOverview({ overview, edit, setEdit, busy, error, changed, discard, save, welcome, autoAnalyze }:
  ReturnType<typeof useStoryEditor> & { welcome?: boolean; autoAnalyze?: boolean }) {
  const { t } = useTranslation("dashboard");
  const empty = !STORY_FIELDS.some(field => overview[field]);
  const start = () => setEdit({ base: overview, draft: overview });
  return <section className={welcome ? "surface-raised flex flex-col gap-3 rounded-2xl p-5 text-sm ring-1 ring-border/60" : "space-y-3"}>
    <header className={welcome ? "flex flex-wrap items-center justify-between gap-2" : "flex items-center justify-between"}>
      <h2 className={welcome ? "flex items-center gap-2 text-lg font-semibold" : "font-semibold"}>
        {welcome && <Sparkles aria-hidden className="size-5 shrink-0 text-primary" />}
        {t("project_settings_story_title")}
      </h2>
      {autoAnalyze && <span className="rounded-full bg-muted px-2 py-1 text-xs text-muted-foreground">{t("source_auto_analysis")}</span>}
      {!edit && !(welcome && empty) && <Button variant="ghost" size="xs" onClick={start}>
        {t("common:edit")}
      </Button>}
    </header>
    {edit ? <fieldset disabled={busy} className="min-w-0 space-y-3">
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
    </fieldset> : empty ? <>
      <p className={welcome ? "leading-relaxed text-muted-foreground" : "text-muted-foreground"}>{t(autoAnalyze ? "source_analysis_hint" : "source_empty_story")}</p>
      {welcome && <Button variant="link" size="sm" className="self-start px-0 text-muted-foreground" onClick={start}>
        {t("source_manual_story")}
      </Button>}
    </> : <>
      {overview.synopsis && <Synopsis text={overview.synopsis} />}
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
  const shots = episodes.reduce((sum, ep) => sum + (ep.item_count ?? 0), 0);
  return <section className="space-y-2 border-t pt-4">
    <header className="flex flex-wrap items-center justify-between gap-1">
      <h2 className="font-semibold">{t("source_progress")}</h2>
      <span className="text-xs text-muted-foreground tabular-nums">
        {t("lobby_card_episode_count", { count: episodes.length })} · {t("source_shots", { count: shots })}
      </span>
    </header>
    {!episodes.length && <p className="text-sm leading-relaxed text-muted-foreground">{t("source_empty_episodes")}</p>}
    <ol>
      {episodes.map((ep, index) => (
        <li key={ep.episode} className="group flex items-center">
          <button className="block min-w-0 flex-1 cursor-pointer rounded-lg px-2 py-2.5 text-left hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
            onClick={() => go(switchEpisode(location, ep.episode))}>
            <span className="flex items-center gap-2">
              <span aria-hidden className="font-mono text-xs text-muted-foreground">
                {String(index + 1).padStart(2, "0")}
              </span>
              {ep.title && <span className="sr-only">{t("studio_episode_number", { episode: index + 1 })}</span>}
              <span className="min-w-0 flex-1 truncate font-medium" title={ep.title}>
                {episodeDisplayName(episodes, ep.episode, t)}
              </span>
              <span className="text-xs text-muted-foreground">{t(`episode_status_label_${ep.status ?? "draft"}`)}</span>
            </span>
            <span className="mt-2 flex gap-3 text-xs text-muted-foreground tabular-nums">
              <Progress label={t("storyboard")} progress={ep.storyboards} />
              <Progress label={t("video")} progress={ep.videos} />
            </span>
          </button>
          <EpisodeActions episodes={episodes} index={index} />
        </li>
      ))}
    </ol>
  </section>;
}

function ProjectSourceInspector({ project, story }: { project: ProjectData; story: ReturnType<typeof useStoryEditor> }) {
  const { t } = useTranslation("dashboard");
  const { episodes, whole_source_files: files = [] } = project;
  return <div className="space-y-5 text-sm">
    <StoryOverview {...story} />
    <EpisodeLedger episodes={episodes} />
    {!!files.length && <section className="space-y-3 border-t pt-4">
      <h2 className="font-semibold">{t("source_files")}</h2>
      <ul className="space-y-2 text-muted-foreground">
        {files.map(({ source_file }) => <li key={source_file} className="flex items-center gap-2 wrap-anywhere">
          <FileText className="size-4 shrink-0" />{source_file.split("/").pop()}
        </li>)}
      </ul>
    </section>}
  </div>;
}

// 概览可能在侧栏和抽屉间切换甚至暂时卸载，故事草稿和离开保护跟随整个页面。
export default function ProjectSourceWorkspace({ children }: { children: (stage: ReactNode, inspector: ReactNode) => ReactNode }) {
  const project = useStudioProject();
  const story = useStoryEditor(project?.overview);
  if (!project) return children(<SourceDeskSkeleton />, <InspectorSkeleton />);
  if (project.content_mode === "ad") return null;
  const first = isSourceWelcome(project);
  return children(
    <StudioProjectSource metadata={project} story={first ? story : null} />,
    first ? null : <ProjectSourceInspector project={project} story={story} />,
  );
}
