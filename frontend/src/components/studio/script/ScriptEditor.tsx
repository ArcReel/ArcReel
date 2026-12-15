import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef } from "react";
import { useTranslation } from "react-i18next";
import { History, Plus, Sparkles } from "lucide-react";
import { ButtonGroup } from "@/components/ui/button-group";
import { Button } from "@/components/ui/button";
import { useModelCapabilities } from "@/hooks/useModelCapabilities";
import { buildMentionLookup } from "@/utils/reference-mentions";
import { defaultMediaModel, useMediaModelConfig } from "../shared/useMediaModelConfig";
import { useStudio, useStudioProject } from "../studio-context";
import { ScriptStatus } from "../StageHeader";
import { useStudioScrollMemory } from "../studio-store";
import { useScript } from "./useScriptManuscript";
import { ScriptCard, type CardAction } from "./ScriptCard";
import { ScriptStreamingView } from "./ScriptStreamingView";
import { ShotSummary } from "./ShotSummary";
import { identity } from "./content";

const HistoryDrawer = lazy(() => import("./ScriptHistory"));
const EpisodeSourceView = lazy(() => import("./EpisodeSourceView"));
const WholeBook = lazy(() => import("./EpisodeSourceView").then(m => ({ default: m.WholeBook })));

function Manuscript() {
  const { t } = useTranslation("dashboard");
  const script = useScript();
  const { cards, kind, active, setActive, draft, patch, remove, timings, sourceDirty, jump, setJump,
    paragraphs, locate, view, canEdit, episode } = script;
  const { location } = useStudio();
  const project = useStudioProject();
  const lookup = useMemo(() => buildMentionLookup(project), [project]);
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
  const remember = useStudioScrollMemory<HTMLDivElement>(`script/${episode}`);
  const bind = useCallback((el: HTMLDivElement | null) => { scroll.current = el; remember(el); }, [remember]);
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
  useLayoutEffect(() => {
    if (!jump || (view !== "body" && view !== "compare")) return;
    const card = Array.from(scroll.current?.querySelectorAll<HTMLElement>("[data-shot-id]") ?? [])
      .find(node => node.dataset.shotId === jump.id);
    if (!card) return;
    const reduce = document.documentElement.dataset.sgMotion === "reduce" || window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    card.scrollIntoView({ block: "center", behavior: reduce ? "auto" : "smooth" });
    const target = jump.id === "new" ? card.querySelector("textarea") : card;
    target?.focus({ preventScroll: true });
    setJump(undefined);
  }, [jump, view, setJump]);
  return <div ref={bind} hidden={view !== "body" && view !== "compare"} className="min-h-0 min-w-0 flex-1 overflow-y-auto">
    <div className="sb-manuscript @container">
      <ScriptStreamingView />
      {cards.map(({ id, row, part }, i) => {
        const locked = sourceDirty || (!canEdit && !draft) || (!!draft && part < 0);
        return <fieldset key={id} className="min-w-0" disabled={locked} title={locked ? t("shot_detail_save_first") : undefined}>
          <ScriptCard id={id} row={row} part={part} kind={kind} active={active === id} select={setActive}
            first={!i} last={i === cards.length - 1} seconds={timings[id] ?? 0} lookup={lookup} defaults={defaults}
            split={part >= 0 && draft?.parts.length === 2} removing={remove?.id === id} action={action} patch={patch} locate={locate}
            passage={view === "compare" ? paragraphs.findIndex(p => p.shots.includes(id)) : undefined} />
        </fieldset>;
      })}
    </div>
  </div>;
}

function ScriptToolbar() {
  const { t } = useTranslation("dashboard");
  const { draft, save, discard, items, begin, at, write, running, latestTask, askAgent, writing, canEdit, meta,
    revision, commit, setRedo, redo, setHistory, setNotice, sourceDirty } = useScript();
  const price = t("agent_approval_estimate_unknown");
  const missing = meta?.source_origin === "none";
  const interrupted = latestTask?.status === "failed" || latestTask?.status === "cancelled";
  if (draft) return <div className="glass-surface flex shrink-0 items-center gap-2 rounded-xl px-3 py-1.5">
    <span className="mr-auto text-sm">{draft.original ? identity(draft.original, draft.kind) : t("script_add")} · #{draft.base}</span>
    <Button variant="ghost" onClick={discard}>{t("common:cancel")}</Button>
    <Button onClick={() => void save()}>{t("common:save")}</Button>
  </div>;
  return <>
    <div className="flex flex-wrap items-center gap-1">
      {missing && <p className="basis-full text-xs text-muted-foreground">{t("script_plan_refused_episode_source_missing")}</p>}
      {!running && !interrupted && <Button size="sm" disabled={!canEdit || missing || sourceDirty} onClick={() => void write()}>
        <Sparkles />{t(items.length ? "writing_continue" : "writing_start")} · {price}
      </Button>}
      <Button size="sm" variant="outline" disabled={!canEdit || sourceDirty} onClick={() => void begin(at(items.length - 1))}>
        <Plus />{t(items.length ? "script_add" : "script_first")}
      </Button>
      <Button size="sm" variant="ghost" onClick={() => askAgent()}>{t("script_agent")}</Button>
      {revision && writing && <Button size="sm" variant="ghost" disabled={running || sourceDirty}
        onClick={() => void commit(revision, { op: "undo_generation", revision: writing.revision })}>{t("script_undo_generation")}</Button>}
      {revision && !!items.length && <Button size="sm" variant="ghost" disabled={running || missing || sourceDirty}
        onClick={() => setRedo(revision)}>{t("writing_redo")}</Button>}
      <Button size="icon-sm" variant="ghost" className="ml-auto" aria-label={t("script_history")} title={t("script_history")}
        disabled={!revision || running || sourceDirty}
        onMouseEnter={() => { void import("./ScriptHistory"); }}
        onFocus={() => { void import("./ScriptHistory"); }}
        onClick={() => { setNotice(""); setRedo(undefined); setHistory(true); }}><History /></Button>
    </div>
    {redo && redo === revision && !running && <div role="alert" className="space-y-2 rounded-xl bg-destructive/5 p-3 text-sm">
      <p>{t("writing_warning")}</p>
      <Button variant="destructive" onClick={() => void write(redo)}>{t("writing_replace")} · {price}</Button>
      <Button variant="ghost" onClick={() => setRedo(undefined)}>{t("common:cancel")}</Button>
    </div>}
  </>;
}

export function ScriptEditor() {
  const { t } = useTranslation("dashboard");
  const { read, editor, busy, meta, ad, view, changeView, canEdit, notice, draft, review, current, latest, anchor, adopt,
    source, sourceOpened, setSourceOpened, history, kind } = useScript();
  useEffect(() => {
    void import("./EpisodeSourceView");
  }, []);
  const warmSource = () => {
    void import("./EpisodeSourceView");
    if (!sourceOpened) setSourceOpened(true);
  };
  return <div ref={editor} className="sb-editor flex min-h-0 flex-1 flex-col">
    <fieldset disabled={busy} className="flex min-h-0 min-w-0 flex-1 flex-col">
      <div className="max-h-[42%] shrink-0 space-y-2 overflow-y-auto border-b px-4 py-2">
        <nav className="flex flex-wrap items-center gap-2">
          <h2 className="text-lg font-semibold tracking-tight">{t("studio_stage_script")}</h2>
          <div className="mr-auto"><ScriptStatus {...read} /></div>
          {meta && <>
          <ButtonGroup className="sb-switch">{(["body", "episode", "compare"] as const).map(next =>
            <button type="button" key={next} aria-pressed={next === view} disabled={next === "compare" && !canEdit && !draft}
              onMouseEnter={next !== "body" ? warmSource : undefined}
              onFocus={next !== "body" ? warmSource : undefined}
              onClick={() => changeView(next)}>{t(`source_${next}`)}</button>)}</ButtonGroup>
          {!ad && <Button size="sm" variant={view === "book" ? "secondary" : "ghost"} aria-pressed={view === "book"}
            onClick={() => changeView("book")}>{t("source_book")}</Button>}
          </>}
        </nav>
        {notice && !history && <p role="alert" className="rounded-lg bg-muted p-2 text-sm wrap-anywhere">{notice}</p>}
        {(view === "body" || view === "compare") && meta && <ScriptToolbar />}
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
          <Suspense fallback={<div className="paper space-y-4 p-4 opacity-50" aria-busy="true"><div className="h-4 w-4/5 rounded bg-muted" /><div className="h-4 w-11/12 rounded bg-muted" /><div className="h-4 w-3/4 rounded bg-muted" /></div>}><EpisodeSourceView /></Suspense>
        </div>}
        <Manuscript />
        {view === "book" && <div className="min-w-0 flex-1 overflow-auto p-4"><Suspense fallback={t("common:loading")}><WholeBook /></Suspense></div>}
      </div>
    </fieldset>
    {history !== undefined && <Suspense><HistoryDrawer /></Suspense>}
  </div>;
}
