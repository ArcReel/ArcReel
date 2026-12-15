import { lazy, Suspense, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { MoreHorizontal } from "lucide-react";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { SOURCE_FILE_ACCEPT, SOURCE_FILE_FORMATS_LABEL } from "@/utils/projects/source-files";
import { episodeSourceCharCount } from "@/utils/tasks/text-task-progress";
import { useStudio } from "../studio-context";

import { useScript } from "./useScriptManuscript";
import { SourcePaperReader } from "./SourcePaperReader";
import { SourceKindSelect } from "./SourceKindSelect";
import { useEpisodeSource } from "./useEpisodeSource";
import { ShotPresence } from "../shots/ShotPresence";

const SourceImportDialog = lazy(() => import("./SourceImportDialog"));
const AGENT_PASSAGE_LIMIT = 500;

export default function EpisodeSourceView() {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const { meta, episode, items, at, begin, askAgent, canEdit, draft, paragraphs, focusShot, passage } = useScript();
  const { base, latest, setBase, setLatest, text, setText, sourceKind, setKind, selection, select,
    patch, setPatch, busy, message, setMessage, stale, dirty, textChanged, kindChanged, editingText,
    conflictingText, storyPrice, save, load, preview } = useEpisodeSource();
  const [editing, setEditing] = useState(false);
  const [incoming, setIncoming] = useState<File>();
  const file = useRef<HTMLInputElement>(null);
  const longPassage = episodeSourceCharCount(selection) > AGENT_PASSAGE_LIMIT;
  const edit = editing || !text || textChanged || kindChanged;
  function receive(input?: File) {
    if (editingText) setMessage(t("shot_detail_save_first"));
    else if (!busy && !stale && !draft) setIncoming(input);
  }
  return (
    <fieldset disabled={busy || stale || !!draft} className="@container min-h-full min-w-0 space-y-2 p-2"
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
                {t("source_overwrite")}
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
          <input type="file" hidden accept={SOURCE_FILE_ACCEPT} ref={file}
            onChange={event => { receive(event.target.files?.[0]); event.target.value = ""; }} />
          {edit && <div className="flex flex-wrap items-center gap-1">
            <SourceKindSelect value={sourceKind} onChange={next => { setKind(next); setMessage(""); }} />
            <Button size="sm" variant="ghost" disabled={editingText} onClick={() => file.current?.click()}>{t("source_import_file")}</Button>
            <Button className="ml-auto" size="sm" variant="ghost" onClick={() => {
              setEditing(false); load(latest ?? base); setMessage("");
            }}>{t("common:cancel")}</Button>
            <Button size="sm" disabled={!dirty || !!latest || !text.trim()} onClick={() => { setEditing(false); void save(); }}>
              {t("common:save")}
            </Button>
          </div>}
          {storyPrice && <p className="text-sm text-muted-foreground">{t("source_story")}{storyPrice}</p>}
          {edit ? <Textarea className="min-h-64 leading-relaxed" aria-label={t("source_episode")} readOnly={!!patch}
            value={text} placeholder={t("source_drop") + " · " + SOURCE_FILE_FORMATS_LABEL}
            onChange={event => { setText(event.target.value); select(""); setMessage(""); }}
            onSelect={event => {
              const el = event.currentTarget;
              select(el.value.slice(el.selectionStart, el.selectionEnd));
            }} /> : <SourcePaperReader text={text} paragraphs={paragraphs} focusShot={focusShot} passage={passage}
              onSelect={select} tools={!patch && <>
                {meta?.cut_from && <button className="max-w-[30%] truncate rounded-full bg-muted px-2 py-1 text-xs text-muted-foreground hover:text-primary"
                  onClick={() => go({ ...location, view: "source", episode: null, selection: null })}>
                  {t("source_cut_from", { file: meta.cut_from.split("/").pop() })}
                </button>}
                <Button size="sm" variant="ghost" onClick={() => { setEditing(true); select(""); }}>{t("source_edit")}</Button>
                <DropdownMenu>
                  <DropdownMenuTrigger render={<Button size="icon-xs" variant="ghost" aria-label={t("source_kind")} />}><MoreHorizontal /></DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    <DropdownMenuItem onClick={() => setEditing(true)}>{t("source_kind")} · {t(`source_kind_${sourceKind}`)}</DropdownMenuItem>
                    <DropdownMenuItem onClick={() => file.current?.click()}>{t("source_import_file")}</DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </>} />}
          {patch ? <div className="glass-surface sticky bottom-2 grid gap-2 rounded-xl p-3 text-sm">
            <label className="max-h-40 overflow-auto wrap-anywhere">
              {t("source_replace")} · {patch.old_text}
              <Textarea value={patch.new_text} onChange={event => setPatch({ ...patch, new_text: event.target.value })}/>
            </label>
            <div className="flex justify-end gap-2">
              <Button size="sm" variant="ghost" onClick={() => { load(latest ?? base); setMessage(""); }}>{t("common:cancel")}</Button>
              <Button size="sm" disabled={!!latest} onClick={() => void save()}>{t("common:save")}</Button>
            </div>
          </div> : <ShotPresence className="shot-status sticky bottom-2">
            {!edit && !!selection.trim() && <div className="glass-surface flex flex-wrap gap-1.5 rounded-xl p-2">
              {dirty && <p className="basis-full text-xs">{t("shot_detail_save_first")}</p>}
              {longPassage && <p className="basis-full text-xs">{t("source_agent_limit", { limit: AGENT_PASSAGE_LIMIT })}</p>}
              <Button size="sm" disabled={dirty || !canEdit} onClick={() => void begin(at(items.length - 1), selection)}>
                {t("script_from_source")}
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
