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

import { useStudio, useStudioProject } from "./studio-context";
import { SourcePaperReader } from "./script/SourcePaperReader";
import { SourceKindSelect } from "./script/SourceKindSelect";
import { linkParagraphs } from "./script/manuscript";
import { useSourceFeedback, willGenerateStory } from "./script/useEpisodeSource";
import { EpisodeActions, NewEpisode } from "./EpisodeActions";
import { switchEpisode } from "./studio-location";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { STORY_FIELDS, storySetting } from "../pages/project-settings/project-settings-form";
import { ChevronRight } from "lucide-react";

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
  const files = metadata?.whole_source_files?.length;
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
      <h2 className="text-base font-semibold">{t("source_whole")}</h2>
      <p className="text-sm text-muted-foreground">{t("source_independent")}</p>
      <ul className="flex flex-wrap gap-2 text-sm">
        {metadata?.whole_source_files?.map(({source_file}) => <li key={source_file} className="rounded-lg bg-muted px-2 py-1 wrap-anywhere">
          {source_file}
        </li>)}
      </ul>
      {book ? (
        <>
          <h3 className="font-semibold wrap-anywhere">{book.source_file} · {t("source_offset", { offset: book.offset })}</h3>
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
              confirm ? <>
                <p className="basis-full text-sm">{t("source_assist_scope")}{modelPrice}</p>
                <Button disabled={!!draft || planningBusy} onClick={() => { setConfirm(false); split("assisted"); }}>{t("common:confirm")}</Button>
                <Button variant="ghost" onClick={() => setConfirm(false)}>{t("common:cancel")}</Button>
              </> : <Button variant="outline" disabled={!!draft || planningBusy} onClick={() => setConfirm(true)}>
                {t("source_assist")}
              </Button>
            )}
          </div>
        </>
      ) : (
        book === null && !!files && <p>{t("source_done")}</p>
      )}
      <details open={!files} className="space-y-3 border-t pt-3">
        <summary className="cursor-pointer font-medium">{t("source_append")}</summary>
        {storyPrice && <p className="text-sm text-muted-foreground">{t("source_story")}{storyPrice}</p>}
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
            {t("source_import_file")}
          </Button>
          <Button disabled={!draft.trim()} onClick={() => void upload()}>
            {t("source_append")}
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
  return <details className="group/story rounded-xl bg-muted/50 p-4">
    <summary className="flex cursor-pointer list-none items-center gap-2 font-semibold">
      <ChevronRight className="size-4 shrink-0 group-open/story:rotate-90" />
      <span className="shrink-0 whitespace-nowrap">{t("project_settings_story_title")}</span>
      <span className="min-w-0 truncate text-sm font-normal text-muted-foreground group-open/story:hidden">{overview.synopsis}</span>
    </summary>
    <fieldset disabled={busy} className="mt-4 space-y-3 text-sm">
      {STORY_FIELDS.map(field => <label key={field} className="grid grid-cols-[6rem_1fr] gap-3">
        <span className="text-muted-foreground">{t(field)}</span>
        {edit ? <Textarea rows={field === "synopsis" ? 3 : 1} value={edit.draft[field]}
          onChange={e => setEdit({ ...edit, draft: { ...edit.draft, [field]: e.target.value } })} />
          : <span className="whitespace-pre-wrap wrap-anywhere">{overview[field] || "—"}</span>}
      </label>)}
      {error && <p role="alert" className="text-warn">{error}</p>}
      <div className="flex justify-end gap-1">
        {edit ? <>
          <Button variant="ghost" size="sm" onClick={discard}>{t("common:cancel")}</Button>
          <Button size="sm" disabled={!changed.length} onClick={() => void save()}>{t("common:save")}</Button>
        </> : <Button variant="outline" size="sm" onClick={() => setEdit({ base: overview, draft: overview })}>{t("common:edit")}</Button>}
      </div>
    </fieldset>
  </details>;
}

export default function StudioProjectSource() {
  const { t } = useTranslation("dashboard");
  const { go, location } = useStudio();
  const project = useStudioProject();
  if (!project || project.content_mode === "ad") return null;
  const episodes = project.episodes;
  return <div className="mx-auto max-w-4xl space-y-6 p-6">
    <section>
      <header className="mb-3 flex items-center justify-between">
        <h2 className="text-base font-semibold">{t("studio_episodes")} · {episodes.length}</h2>
        <NewEpisode />
      </header>
      <ol className="max-h-[36vh] divide-y overflow-y-auto">
        {episodes.map((ep, index) => <li key={ep.episode} className="group flex items-center gap-2 py-1">
          <button className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1 rounded-lg p-2 text-left hover:bg-muted"
            onClick={() => go(switchEpisode(location, ep.episode))}>
            <span className="min-w-32 flex-1 truncate font-medium">{ep.title ? t("studio_episode_full", {episode: ep.episode, title: ep.title}) : t("studio_episode_number", {episode: ep.episode})}</span>
            <span className="text-xs text-muted-foreground tabular-nums">
              {t(`episode_status_label_${ep.status ?? "draft"}`)} · {t("studio_shots_count", { count: ep.item_count ?? 0 })} · {t("storyboard")} {ep.storyboards?.available ?? 0}/{ep.storyboards?.total ?? 0} · {t("video")} {ep.videos?.available ?? 0}/{ep.videos?.total ?? 0}
            </span>
          </button>
          <EpisodeActions episodes={episodes} index={index} />
        </li>)}
      </ol>
    </section>
    <StoryOverview />
    <WholeBook />
  </div>;
}
