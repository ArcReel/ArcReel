import { useMemo, useRef } from "react";
import { useTranslation } from "react-i18next";
import { ArrowDown, Upload } from "lucide-react";
import { Button, buttonVariants } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import type { SourceKind } from "@/types/projects/episodes-view";
import { SOURCE_FILE_ACCEPT, SOURCE_FILE_EXTENSIONS } from "@/utils/projects/source-files";
import { episodeSourceCharCount } from "@/utils/tasks/text-task-progress";
import { NewEpisode } from "./EpisodeActions";
import { SourceKindSelect } from "./script/SourceKindSelect";

export function SourceIntake({ adding, first, draft, setDraft, kind, setKind, dragging, receive }: {
  adding: boolean;
  first: boolean;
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
  const count = useMemo(() => episodeSourceCharCount(draft), [draft]);
  return (
    <div className="sb-source-page flex min-h-0 flex-1 flex-col overflow-y-auto px-6 py-5 @min-[38rem]/desk:px-8">
      <div className="mx-auto flex min-h-0 w-full max-w-[46rem] flex-1 flex-col gap-4">
        <header className="space-y-1">
          <h3 className="text-lg font-semibold">{t(adding ? "source_import_more" : "source_import_project")}</h3>
          <p className="text-sm leading-relaxed text-muted-foreground">
            {t(adding ? "source_book_impact" : first ? "source_workflow" : "source_intro")}
          </p>
        </header>
        {first && !adding && (
          <div className="grid grid-cols-1 gap-3 @xl/desk:grid-cols-2">
            <div className="space-y-1 rounded-2xl bg-primary/[0.04] p-4 ring-2 ring-primary">
              <p className="flex items-center justify-between gap-2 text-sm font-semibold">
                {t("source_split_path")}<ArrowDown aria-hidden className="size-4 shrink-0 text-primary" />
              </p>
              <p className="text-xs leading-relaxed text-muted-foreground">{t("source_split_hint")}</p>
            </div>
            <NewEpisode variant="card" />
          </div>
        )}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <SourceKindSelect value={kind} onChange={setKind} />
          <p className="flex-[1_1_14rem] text-xs leading-relaxed text-muted-foreground">{t(`source_kind_${kind}_desc`)}</p>
        </div>
        <input hidden type="file" ref={file} accept={SOURCE_FILE_ACCEPT}
          onChange={event => { receive(event.target.files?.[0]); event.target.value = ""; }} />
        <button type="button" disabled={!!draft} aria-label={t("studio_new_source_pick")} data-dragging={dragging && !draft}
          className="flex w-full cursor-pointer flex-wrap items-center gap-3 rounded-2xl border border-dashed border-border/80 bg-muted/35 px-4 py-3.5 text-left transition-colors enabled:hover:border-primary/60 enabled:hover:bg-primary/5 focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed data-[dragging=true]:border-primary data-[dragging=true]:bg-primary/8"
          onClick={() => file.current?.click()}>
          <span className="grid size-9 shrink-0 place-items-center rounded-xl bg-primary/10 text-primary"><Upload className="size-4" /></span>
          <span className="flex min-w-0 flex-[1_1_12rem] flex-col gap-1.5">
            <span className="text-sm font-medium">{t(draft ? "source_paste_pending" : "source_pick_hint")}</span>
            <span className="flex flex-wrap gap-1">
              {SOURCE_FILE_EXTENSIONS.map(ext => <span key={ext} className="rounded-md bg-background/80 px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
                {ext.slice(1).toUpperCase()}
              </span>)}
            </span>
          </span>
          <span className={buttonVariants({ variant: "outline", size: "sm", className: draft ? "opacity-50" : "" })}>
            {t("studio_new_source_pick")}
          </span>
        </button>
        <div className="flex min-h-[15rem] flex-1 flex-col overflow-hidden rounded-2xl border border-border/70 bg-card shadow-2xs transition-[border-color,box-shadow] focus-within:border-primary/50 focus-within:ring-3 focus-within:ring-primary/12">
          <div className="flex min-h-10 shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border/50 bg-muted/20 px-4 py-2 text-xs text-muted-foreground">
            <span>{t("source_paste")}</span>
            <span className="flex items-center gap-2 tabular-nums">
              {t("source_chars", { count })}
              {!!draft && <Button variant="ghost" size="xs" className="-my-1" onClick={() => {
                setDraft("");
                paper.current?.focus();
              }}>{t("source_clear")}</Button>}
            </span>
          </div>
          <Textarea ref={paper} aria-label={t("source_import")} value={draft} onChange={event => setDraft(event.target.value)}
            className="field-sizing-fixed min-h-0 max-h-none flex-1 resize-none rounded-none border-0 bg-transparent px-4 py-3.5 text-[1.04rem] leading-[1.9] shadow-none focus-visible:ring-0 dark:bg-transparent" />
        </div>
      </div>
    </div>
  );
}
