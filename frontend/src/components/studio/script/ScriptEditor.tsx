import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { BookOpen, History, MoreHorizontal, PenLine, Plus, Sparkles } from "lucide-react";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import type { EpisodeScriptSnapshot } from "@/api/types";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { EpisodeSourceSkeleton, HistorySkeleton, ScriptCardsSkeleton } from "../shared/StudioSkeleton";
import { Button } from "@/components/ui/button";
import { useModelCapabilities } from "@/hooks/useModelCapabilities";
import { buildMentionCandidates } from "../shots/ShotMentionPicker";
import { defaultMediaModel, useMediaModelConfig } from "../shared/useMediaModelConfig";
import { useStudio, useStudioProject } from "../studio-context";
import { ScriptStatus } from "../StageHeader";
import { useStudioScrollMemory } from "../studio-store";
import { StoryDraftStage } from "../lobby/StoryDraftStage";
import { useScript } from "./useScriptManuscript";
import { ScriptCard, type CardAction } from "./ScriptCard";
import { ShotSummary } from "./ShotSummary";
import { identity } from "./content";
import { useVirtualList } from "./useVirtualList";

const groupViews = ["episode", "compare", "body"] as const;
const RevisionPair = lazy(() => import("./ScriptHistory"));
const EpisodeSourceView = lazy(() => import("./EpisodeSourceView"));

function Manuscript() {
  const { t } = useTranslation("dashboard");
  const script = useScript();
  const { cards, kind, active, setActive, draft, patch, remove, timings, sourceDirty, jump, setJump,
    paragraphs, locate, view, canEdit, episode, busy, lookup } = script;
  const { location } = useStudio();
  const project = useStudioProject();
  const candidates = useMemo(() => buildMentionCandidates(project), [project]);
  const shotToParagraph = useMemo(() => {
    const map = new Map<string, number>();
    for (let i = 0; i < paragraphs.length; i++) {
      for (const shotId of paragraphs[i].shots) {
        if (!map.has(shotId)) map.set(shotId, i);
      }
    }
    return map;
  }, [paragraphs]);
  const config = useMediaModelConfig(cards[0]?.id ?? null);
  const reference = kind === "video_units";
  const configured = !!defaultMediaModel("video", project, config?.settings, reference, false);
  const checkVideo = configured || (config !== undefined && config?.options.video_backends.length !== 0);
  const caps = useModelCapabilities({ projectName: location.project, usesReferenceImages: reference,
    enabled: cards.length > 0 && checkVideo });
  const tiers = caps.supportedDurations ?? caps.rawDurations;
  const pending = caps.loading || (!configured && config === undefined);
  const defaults = useMemo(() => ({ tiers, loading: pending, checkVideo }), [tiers, pending, checkVideo]);
  const scroll = useRef<HTMLDivElement>(null);
  const [scrollEl, setScrollEl] = useState<HTMLDivElement | null>(null);
  const [listEl, setListEl] = useState<HTMLDivElement | null>(null);
  const remember = useStudioScrollMemory<HTMLDivElement>(`script/${episode}`);
  const bind = useCallback((el: HTMLDivElement | null) => {
    scroll.current = el;
    setScrollEl(el);
    remember(el);
  }, [remember]);
  const commands = useRef(script);
  useLayoutEffect(() => { commands.current = script; });
  // One command handler for the whole manuscript. Typing only changes the edited card.
  const action = useCallback((id: string, command: CardAction) => {
    const { revision, at, commit, items, kind, remove, setRemove, begin } = commands.current;
    if (!revision) return;
    const index = items.findIndex(item => identity(item, kind) === id);
    if (index < 0) return;
    switch (command) {
      case "insert": void begin(id); break;
      case "up":
      case "down": void commit(revision, { op: "move_after", id, after_id: at(command === "up" ? index - 2 : index + 1) }); break;
      case "delete": setRemove({ base: revision, id }); break;
      case "cancel": setRemove(undefined); break;
      case "confirm": if (remove?.id === id) void commit(remove.base, { op: "remove", id }); break;
    }
  }, []);
  const pinnedIndices = useMemo(() => {
    const pinned: number[] = [];
    for (let i = 0; i < cards.length; i++) {
      const c = cards[i];
      if (c.part >= 0 || c.id === active || c.id === jump?.id || c.id === remove?.id) {
        // Keep immediate neighbors of the active/draft card mounted so Tab / Shift+Tab never skips across virtualized gaps.
        if (c.id === active || c.part >= 0) {
          if (i > 0) pinned.push(i - 1);
          pinned.push(i);
          if (i + 1 < cards.length) pinned.push(i + 1);
        } else {
          pinned.push(i);
        }
      }
    }
    return pinned;
  }, [cards, active, jump?.id, remove?.id]);
  const getCardKey = useCallback((i: number) => cards[i].id, [cards]);
  const manuscriptVisible = view === "body" || view === "compare";
  const virtual = useVirtualList({
    count: cards.length,
    getKey: getCardKey,
    estimateHeight: 220,
    overscanPx: 600,
    threshold: 24,
    scrollElement: scrollEl,
    listElement: listEl,
    pinnedIndices,
    visible: manuscriptVisible,
  });
  useLayoutEffect(() => {
    if (!jump || !manuscriptVisible) return;
    if (cards.length > 0 && !cards.some(c => c.id === jump.id)) {
      setJump(undefined);
      return;
    }
    const card = Array.from(scroll.current?.querySelectorAll<HTMLElement>("[data-shot-id]") ?? [])
      .find(node => node.dataset.shotId === jump.id);
    if (!card) return;
    const reduce = document.documentElement.dataset.sgMotion === "reduce";
    card.scrollIntoView({ block: "center", behavior: reduce ? "auto" : "smooth" });
    const target = jump.id === "new" ? card.querySelector<HTMLElement>("textarea, [role='combobox'], [role='textbox']") : card;
    target?.focus({ preventScroll: true });
    setJump(undefined);
  }, [jump, manuscriptVisible, cards, setJump]);
  return <div ref={bind} hidden={!manuscriptVisible} className="min-h-0 min-w-0 flex-1 overflow-y-auto">
    <div ref={setListEl} className="sb-manuscript @container">
      {!cards.length && <EmptyScript />}
      {virtual.segments.map((seg) => {
        if (seg.type === "spacer") {
          return <div key={seg.key} style={{ height: seg.height }} aria-hidden />;
        }
        const i = seg.index;
        const { id, row, part } = cards[i];
        const locked = sourceDirty || (!canEdit && !draft) || (!!draft && part < 0);
        const isActive = active === id || part >= 0;
        return <fieldset key={id} ref={virtual.virtualized ? virtual.getItemRef(id) : undefined}
          className="min-w-0" disabled={locked} title={locked ? t("shot_detail_save_first") : undefined}>
          <ScriptCard id={id} row={row} part={part} kind={kind} active={isActive} select={setActive}
            first={!i} last={i === cards.length - 1} seconds={timings[id] ?? 0} lookup={lookup} candidates={candidates}
            projectName={location.project} disabled={isActive ? locked || busy : false} defaults={defaults}
            split={part >= 0 && draft?.parts.length === 2} removing={remove?.id === id} action={action} patch={patch} locate={locate}
            actions={draft && part === draft.parts.length - 1 ? <DraftActions /> : null}
            passage={view === "compare" ? (shotToParagraph.get(id) ?? -1) : undefined} />
        </fieldset>;
      })}
    </div>
  </div>;
}

function DraftActions() {
  const { t } = useTranslation("dashboard");
  const { save, discard } = useScript();
  return <div className="glass-surface sticky bottom-1 mt-3 flex justify-end gap-2 rounded-xl p-1.5">
    <Button size="sm" variant="ghost" onClick={discard}>{t("common:cancel")}</Button>
    <Button size="sm" onClick={() => void save()}>{t("common:save")}</Button>
  </div>;
}

function EmptyScript() {
  const { t } = useTranslation("dashboard");
  const { read, meta, episode, canEdit, author, changeView, begin, sourceDirty } = useScript();
  const project = useStudioProject();
  if (read.status === "loading") return <ScriptCardsSkeleton />;
  if (!canEdit) return <ScriptStatus {...read} />;
  const missing = meta?.source_origin !== "own";
  if (missing && !sourceDirty && project?.from_idea && meta?.episode === 1) return <StoryDraftStage />;
  return <div className="mx-auto mt-12 max-w-xl space-y-4 text-center">
    <h3 className="font-semibold">{t("studio_script_missing")}</h3>
    <div className="flex flex-wrap justify-center gap-3">
      {missing && <button className="flex min-h-28 min-w-44 flex-1 flex-col items-center justify-center gap-3 rounded-xl border hover:bg-muted"
        onClick={() => changeView("episode")}><BookOpen className="text-primary" />{t("script_import_source")}</button>}
      <button className="flex min-h-28 min-w-44 flex-1 flex-col items-center justify-center gap-3 rounded-xl border hover:bg-muted"
        disabled={sourceDirty} onClick={() => void begin(null)}><PenLine className="text-primary" />{t("script_first")}</button>
    </div>
    {missing && <Button size="sm" variant="ghost" disabled={author.pending || sourceDirty} onClick={() => author.prefill(
      t("idea_to_script", { episode }), t("idea_to_script_session_title", { episode }),
    )}>{t("script_agent")}</Button>}
  </div>;
}

function ScriptToolbar() {
  const { t } = useTranslation("dashboard");
  const { items, begin, at, author, askAgent, writing, canEdit, meta, episode,
    revision, setHistory, setNotice, draft, sourceDirty } = useScript();
  const source = meta?.source_origin === "own";
  const partial = (writing && !writing.completed_source_digest) || meta?.script_status === "segmented";
  const generate = source && (!items.length || partial);
  const history = t("script_history") + " #" + revision;
  const warmHistory = () => { void import("./ScriptHistory").catch(() => undefined); };
  if (!canEdit) return null;
  const readOnly = !!draft || sourceDirty;
  return <>
    {!readOnly && (generate ? <Button size="sm" disabled={author.pending} onClick={() => askAgent()}>
      <Sparkles />{t(partial ? "writing_continue" : "writing_start")}
    </Button> : items.length > 0 && <Button size="sm" onClick={() => void begin(at(items.length - 1))}>
      <Plus />{t("script_add")}
    </Button>)}
    {!!revision && <Button size="icon-sm" variant="ghost" aria-label={history} title={history}
      onMouseEnter={warmHistory} onFocus={warmHistory}
      onClick={() => { if (!readOnly) setNotice(""); setHistory(true); }}><History /></Button>}
    {!readOnly && !!revision && source && !!items.length && <DropdownMenu>
      <DropdownMenuTrigger render={<Button variant="ghost" size="icon-sm" aria-label={t("more_actions")} />}><MoreHorizontal /></DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {!generate && <>
          <DropdownMenuItem disabled={author.pending} onClick={() => askAgent()}>{t("writing_continue")}</DropdownMenuItem>
          <DropdownMenuSeparator />
        </>}
        <DropdownMenuItem variant="destructive" disabled={author.pending} onClick={() => author.prefill(
          t("redo_request", { episode }), t("redo_session_title", { episode }),
        )}>{t("writing_redo")}</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>}
  </>;
}

export function ScriptEditor() {
  const { t } = useTranslation("dashboard");
  const { editor, busy, meta, view, changeView, notice, draft, sourceDirty, review, current, latest, anchor, adopt,
    source, sourceOpened, setSourceOpened, history, kind, file } = useScript();
  useEffect(() => {
    void import("./EpisodeSourceView").catch(() => undefined);
  }, []);
  const warmSource = () => {
    void import("./EpisodeSourceView").catch(() => undefined);
    if (!sourceOpened) setSourceOpened(true);
  };
  return <div ref={editor} className="sb-editor flex min-h-0 flex-1 flex-col">
    <fieldset disabled={busy} className="flex min-h-0 min-w-0 flex-1 flex-col">
      <nav className="relative z-10 flex h-[48px] shrink-0 items-center gap-1 border-b px-3 max-md:h-auto max-md:min-h-12 max-md:flex-wrap max-md:gap-0.5 max-md:px-2 max-md:py-1 max-md:[&>button]:min-h-10">
        {meta && <>
          <div className="mr-auto max-md:max-w-full" onMouseEnter={warmSource} onFocus={warmSource}>
            <SegmentedControl className="max-md:max-w-full max-md:overflow-x-auto max-md:[&>button]:h-9 max-md:[&>button]:px-2" label={t("studio_stage_script")} value={view} onChange={changeView}
              options={groupViews.map(value => ({ value, label: t(`source_${value}`) }))} />
          </div>
          <ScriptToolbar key={draft || sourceDirty ? "draft" : view} />
        </>}
      </nav>
      <div className="max-h-[42%] shrink-0 space-y-2 overflow-y-auto px-4">
        {notice && !history && <p role="alert" className="rounded-lg bg-muted p-2 text-sm wrap-anywhere">{notice}</p>}
        {review && draft && <section className="space-y-2 rounded-xl border p-3">
          <h3>{t("script_current", { number: review.revision })}</h3>
          {draft.original ? <ShotSummary kind={kind} shot={current} /> :
            latest.map(item => <ShotSummary key={identity(item, kind)} kind={kind} shot={item} />)}
          <Button variant="outline" onClick={adopt}>
            {draft.original && current ? t("script_adopt") : t("script_reanchor", { id: anchor ?? t("script_start") })}
          </Button>
        </section>}
      </div>
      <div className="sb-panes flex min-h-0 flex-1" data-view={view}>
        {sourceOpened && <div hidden={!source} className="sb-source min-h-0 min-w-0 flex-1 overflow-y-auto">
          <Suspense fallback={<EpisodeSourceSkeleton />}><EpisodeSourceView /></Suspense>
        </div>}
        <Manuscript />
      </div>
    </fieldset>
    {history !== undefined && file && <HistoryDrawer key={file} file={file} />}
  </div>;
}

function HistoryDrawer({ file }: { file: string }) {
  const { t } = useTranslation("dashboard");
  const { history, setHistory, busy } = useScript();
  const [cache] = useState(() => new Map<number, EpisodeScriptSnapshot>());
  return <Sheet open={!!history} onOpenChange={open => { if (!busy) setHistory(open); }}>
    <SheetContent className="sb-history surface-canvas bg-background data-[side=right]:w-[min(66rem,94vw)] max-md:data-[side=right]:w-full max-md:data-[side=right]:max-w-full max-md:pb-safe max-md:pt-safe">
      <Suspense fallback={<>
        <SheetHeader className="border-0 px-5 pt-4 pb-3"><SheetTitle>{t("script_history")}</SheetTitle></SheetHeader>
        <HistorySkeleton />
      </>}>
        <RevisionPair cache={cache} file={file} />
      </Suspense>
    </SheetContent>
  </Sheet>;
}
