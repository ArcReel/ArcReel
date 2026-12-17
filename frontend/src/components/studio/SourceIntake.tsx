import { type ReactNode, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ArrowRight, ChevronRight, Clapperboard, Maximize2, Minimize2, Sparkles, Upload } from "lucide-react";
import { cn } from "cn";
import { Button, buttonVariants } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import type { SourceKind } from "@/types/projects/episodes-view";
import { SOURCE_FILE_ACCEPT, SOURCE_FILE_EXTENSIONS } from "@/utils/projects/source-files";
import { episodeSourceCharCount } from "@/utils/tasks/text-task-progress";
import { NewEpisode } from "./EpisodeActions";
import { SourceKindSelect } from "./script/SourceKindSelect";
import { STUDIO_STAGES } from "./studio-location";

function Welcome({ children, story }: { children: ReactNode; story: ReactNode }) {
  const { t } = useTranslation("dashboard");
  const stages = STUDIO_STAGES.map(stage => t(`studio_stage_${stage}`));
  return <div className="sb-source-page min-h-0 flex-1 overflow-y-auto">
    <div className="mx-auto flex w-full max-w-[66rem] flex-1 flex-col gap-5 px-6 py-6 @min-[48rem]/desk:px-8 @min-[48rem]/desk:py-8">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-2xl font-semibold tracking-tight">{t("source_import_project")}</h2>
        <ol aria-label={t("source_workflow")} className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
          <li aria-current="step" className="flex items-center gap-2 rounded-full bg-primary/10 px-3 py-1 font-medium text-primary">
            <span className="size-1.5 rounded-full bg-primary" />{t("source_import")}
          </li>
          {[t("studio_episodes"), ...stages].map(label => <li key={label} className="flex items-center gap-2">
            <ChevronRight aria-hidden className="size-3.5 opacity-60" />{label}
          </li>)}
        </ol>
      </div>
      <div className="grid grid-cols-1 items-start gap-5 @min-[52rem]/desk:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
        <section className="surface-raised flex flex-col gap-4 rounded-2xl p-5 ring-1 ring-border/60">
          {children}
        </section>
        <div className="flex flex-col gap-4">
          <section className="surface-raised flex flex-col gap-4 rounded-2xl p-5 ring-1 ring-border/60">
            <h3 className="flex items-center gap-3 text-lg font-semibold">
              <span className="grid size-10 shrink-0 place-items-center rounded-xl bg-primary/10 text-primary">
                <Clapperboard aria-hidden className="size-5" />
              </span>
              {t("source_first_title")}
            </h3>
            <p className="text-sm leading-relaxed text-muted-foreground">{t("source_first_hint")}</p>
            <ol className="surface-well flex flex-wrap items-center justify-between gap-1 rounded-xl p-3 text-xs font-medium">
              {stages.map((label, index) => <li key={label} className="flex items-center gap-1.5">
                {index > 0 && <ArrowRight aria-hidden className="size-3.5 text-muted-foreground" />}
                <span className="grid size-5 place-items-center rounded-full bg-primary/10 text-primary">{index + 1}</span>
                {label}
              </li>)}
            </ol>
            <NewEpisode variant="first" />
          </section>
          {story}
        </div>
      </div>
    </div>
  </div>;
}

export function SourceIntake({ adding, welcome, draft, setDraft, kind, setKind, dragging, receive }: {
  adding: boolean;
  welcome: { story: ReactNode; storyPrice: string | null; onImport: () => void } | null;
  draft: string;
  setDraft: (text: string) => void;
  kind: SourceKind;
  setKind: (kind: SourceKind) => void;
  dragging: boolean;
  receive: (file?: File) => void;
}) {
  const { t } = useTranslation("dashboard");
  const file = useRef<HTMLInputElement>(null);
  const paper = useRef<HTMLTextAreaElement>(null);
  const [expanded, setExpanded] = useState(false);
  const count = useMemo(() => episodeSourceCharCount(draft), [draft]);
  const toggle = t(expanded ? "source_shrink_input" : "source_expand_input");
  const controls = <>
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
      <SourceKindSelect value={kind} onChange={setKind} />
      <p className="flex-[1_1_14rem] text-xs leading-relaxed text-muted-foreground">{t(`source_kind_${kind}_desc`)}</p>
    </div>
    <input hidden type="file" ref={file} accept={SOURCE_FILE_ACCEPT}
      onChange={event => { receive(event.target.files?.[0]); event.target.value = ""; }} />
    <button type="button" disabled={!!draft} aria-label={t("studio_new_source_pick")} data-dragging={dragging && !draft}
      className={cn("flex w-full cursor-pointer items-center gap-3 rounded-2xl border border-dashed px-4 transition-colors enabled:hover:border-primary/60 enabled:hover:bg-primary/5 focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed data-[dragging=true]:border-primary",
        welcome ? "min-h-48 flex-col justify-center border-primary/40 bg-primary/[0.04] py-5 data-[dragging=true]:bg-primary/10" : "flex-wrap border-border/80 bg-muted/35 py-3.5 text-left data-[dragging=true]:bg-primary/8")}
      onClick={() => file.current?.click()}>
      <span className={cn("grid shrink-0 place-items-center rounded-xl text-primary", welcome ?
        "size-12 border bg-(image:--sg-btn-glass) shadow-sm" : "size-9 bg-primary/10")}>
        <Upload aria-hidden className={welcome ? "size-6" : "size-4"} />
      </span>
      <span className={cn("flex min-w-0 flex-col gap-1.5", welcome ? "items-center" : "flex-[1_1_12rem]")}>
        <span className="text-sm font-medium">{draft ? t("source_paste_pending") : welcome ?
          <>{t("source_drop_prefix")}<span className="text-primary">{t("source_drop_action")}</span></> : t("source_pick_hint")}</span>
        <span className="flex flex-wrap gap-1">
          {SOURCE_FILE_EXTENSIONS.map(ext => <span key={ext} className="rounded-md bg-background/80 px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
            {ext.slice(1).toUpperCase()}
          </span>)}
        </span>
      </span>
      {!welcome && <span className={buttonVariants({ variant: "outline", size: "sm", className: draft ? "opacity-50" : "" })}>
        {t("studio_new_source_pick")}
      </span>}
    </button>
    {welcome && <div className="flex items-center gap-3 text-xs text-muted-foreground">
      <span className="flex-1 border-t" />{t("or_label")}<span className="flex-1 border-t" />
    </div>}
    <div className={cn("flex flex-col overflow-hidden rounded-2xl border border-border/70 shadow-2xs transition-[border-color,box-shadow] focus-within:border-primary/50 focus-within:ring-3 focus-within:ring-primary/12",
      welcome ? "relative bg-muted" : "min-h-[15rem] flex-1 bg-card")}>
      <div className={cn("flex items-center justify-between gap-2 text-xs text-muted-foreground",
        welcome ? "absolute right-2 bottom-1.5" : "min-h-10 shrink-0 flex-wrap border-b border-border/50 bg-muted/20 px-4 py-2")}>
        {!welcome && <span>{t("source_paste")}</span>}
        <span className="flex items-center gap-2 tabular-nums">
          {t("source_chars", { count })}
          {!!draft && <Button variant="ghost" size="xs" className="-my-1" onClick={() => {
            setDraft("");
            paper.current?.focus();
          }}>{t("source_clear")}</Button>}
        </span>
      </div>
      {welcome && <Button variant="ghost" size="icon-sm" aria-label={toggle} title={toggle} aria-expanded={expanded}
        className="absolute top-1.5 right-2 text-muted-foreground" onClick={() => setExpanded(!expanded)}>
        {expanded ? <Minimize2 /> : <Maximize2 />}
      </Button>}
      <Textarea ref={paper} aria-label={t("source_import")} value={draft} onChange={event => setDraft(event.target.value)}
        placeholder={welcome ? t("source_paste") : undefined}
        className={cn("field-sizing-fixed max-h-none resize-none rounded-none border-0 bg-transparent px-4 py-3.5 text-[1.04rem] leading-[1.9] shadow-none focus-visible:ring-0 dark:bg-transparent",
          welcome ? ["mr-10 mb-7 w-auto pr-0 pb-0", expanded ? "min-h-[18rem]" : "min-h-[8.5rem]"] : "min-h-0 flex-1")} />
    </div>
  </>;

  if (welcome) return <Welcome story={welcome.story}>
    {controls}
    <footer className="flex flex-wrap items-center justify-between gap-3 pt-1">
      {welcome.storyPrice !== null && <p className="flex flex-1 items-center gap-2 text-xs leading-relaxed text-muted-foreground">
        <Sparkles aria-hidden className="size-4 shrink-0 text-primary" />{t("source_story")}{welcome.storyPrice}
      </p>}
      <Button size="lg" className="ml-auto px-6" disabled={!draft.trim()} onClick={welcome.onImport}>{t("source_import")}</Button>
    </footer>
  </Welcome>;

  return (
    <div className="sb-source-page flex min-h-0 flex-1 flex-col overflow-y-auto px-6 py-5 @min-[38rem]/desk:px-8">
      <div className="mx-auto flex min-h-0 w-full max-w-[46rem] flex-1 flex-col gap-4">
        <header className="space-y-1">
          <h3 className="text-lg font-semibold">{t(adding ? "source_import_more" : "source_import_project")}</h3>
          <p className="text-sm leading-relaxed text-muted-foreground">{t(adding ? "source_book_impact" : "source_intro")}</p>
        </header>
        {controls}
      </div>
    </div>
  );
}
