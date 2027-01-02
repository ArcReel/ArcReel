import { memo, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { ArrowDown, ArrowUp, ChevronRight, Plus, Scissors, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import type { AssetKind } from "@/types/generation/reference-video";
import { humanizePromptText, type MentionLookup } from "@/utils/reference-mentions";
import { useStudio } from "../studio-context";
import { StoryboardPromptField } from "../shots/StoryboardImagePromptEditor";
import { RichPromptEditor } from "../shots/RichPromptEditor";
import type { MentionCandidate } from "../shots/ShotMentionPicker";
import { ShotPresence } from "../shots/ShotPresence";
import { shapes, shotAssetFields, type Kind, type Shot } from "./content";
import { DialogueOverflowBanner, type DefaultTiers } from "./DialogueOverflowBanner";
import { NamesInput, ShotExcerpt } from "./ShotForm";
import { cachedReferences } from "./refCache";
import type { useScript } from "./useScriptManuscript";

type Script = ReturnType<typeof useScript>;
type CardAction = "insert" | "up" | "down" | "delete" | "confirm" | "cancel";

export const ScriptCard = memo(function ScriptCard({ id, row, part, kind, active, split, seconds,
  first, last, removing, patch, action, defaults, lookup, candidates, projectName, disabled = false, select, passage, locate, actions }: {
  actions: ReactNode; id: string; row: Shot; part: number; kind: Kind; active: boolean;
  split: boolean; seconds: number; first: boolean; last: boolean; removing: boolean;
  patch: Script["patch"]; action: (id: string, command: CardAction) => void; select: Script["setActive"];
  defaults: DefaultTiers; lookup: MentionLookup; candidates?: Partial<Record<AssetKind, MentionCandidate[]>>; projectName?: string; disabled?: boolean; passage?: number; locate: (index: number) => void;
}) {
  const { t } = useTranslation("dashboard");
  const { openFocus } = useStudio();
  const [detailsOpen, setDetailsOpen] = useState(false);
  const { body, cast } = shapes[kind];
  const dirty = part >= 0;
  const refs = cachedReferences(row, kind, lookup);
  const edit = (fields: Shot) => patch(row, Math.max(0, part), fields);
  const divide = split ? undefined : () => patch(row, 0, "split");
  const label = id === "new" ? t("script_add") : id === "split" ? t("script_part", { number: 2 }) : id;
  const status = part >= 0 ? "script_unsaved" : row.pending_authoring || (cast && (!row.image_prompt || !row.video_prompt))
    ? "script_incomplete" : !row.duration_seconds ? "script_untimed" : null;
  return <>
    <article data-shot-id={id} aria-label={label} className="sb-card" tabIndex={-1}
      data-active={active || undefined} onFocus={() => select(id)}>
      <header className="mb-2 flex flex-wrap items-center gap-1">
        <button type="button" className="sb-id" aria-label={t("script_edit") + " " + label} onClick={() => select(id)}>{label}</button>
        <span className="mr-auto flex items-center gap-1.5 text-xs text-muted-foreground">
          {status && <><i className={`size-1.5 rounded-full ${dirty ? "bg-primary" : "bg-warn"}`} />{t(status)}</>}
        </span>
        {passage !== undefined && (passage < 0 ? <span className="text-xs text-muted-foreground">{t("source_unlinked")}</span>
          : <button className="sb-chip" onClick={() => locate(passage)}>¶ {passage + 1}</button>)}
        <label className="mr-1 rounded-lg bg-muted/60 px-2 py-1 font-mono text-xs tabular-nums">
          <input type="number" min={1} step={1} aria-label={t("script_seconds")} className="sb-seconds text-right" style={{width: Math.max(1, String(row.duration_seconds ?? "").length) + "ch"}}
            value={row.duration_seconds ?? ""} placeholder="—"
            onChange={e => edit({ duration_seconds: e.target.value === "" ? null : Number(e.target.value) })}/>s
        </label>
        <div className="sb-actions">
          <Button size="icon-xs" variant="ghost" disabled={dirty || first} aria-label={t("script_up")} title={t("script_up")} onClick={() => action(id, "up")}><ArrowUp /></Button>
          <Button size="icon-xs" variant="ghost" disabled={dirty || last} aria-label={t("script_down")} title={t("script_down")} onClick={() => action(id, "down")}><ArrowDown /></Button>
          <Button size="icon-xs" variant="ghost" disabled={!divide} aria-label={t("script_split")} title={t("script_split")} onClick={divide}><Scissors /></Button>
          <Button size="icon-xs" variant="ghost" disabled={dirty} aria-label={t("script_delete", { id })} title={t("script_delete", { id })} onClick={() => action(id, "delete")}><Trash2 /></Button>
        </div>
      </header>
      {removing && !dirty && <div className="flex justify-end gap-2">
        <Button size="sm" variant="ghost" onClick={() => action(id, "cancel")}>{t("common:cancel")}</Button>
        <Button size="sm" variant="destructive" onClick={() => action(id, "confirm")}>{t("script_delete", { id })}</Button>
      </div>}
      <DialogueOverflowBanner value={row} seconds={seconds} reference={!cast} first={part < 1}
        defaults={defaults} patch={edit} split={divide} />
      {kind === "video_units" ? (
        <div className="sb-field">
          <span>{t(`script_${body}`)}</span>
          {active ? (
            <RichPromptEditor
              value={row.text ?? ""}
              onChange={(next) => edit({ text: next })}
              lookup={lookup}
              candidates={candidates}
              enableMentions
              projectName={projectName}
              placeholder={t("shots_manuscript_hint")}
              ariaLabel={t(`script_${body}`)}
              disabled={disabled}
              variant="inline"
            />
          ) : (
            <button
              type="button"
              disabled={disabled}
              onClick={() => select(id)}
              className="min-h-11 w-full rounded-xl border border-transparent px-2.5 py-1.5 text-left text-base leading-relaxed whitespace-pre-wrap hover:bg-muted/50"
            >
              {row.text ? humanizePromptText(row.text, { formatMentions: true }) : <span className="text-muted-foreground">{t("shots_manuscript_hint")}</span>}
            </button>
          )}
        </div>
      ) : (
        <label className="sb-field sb-headline"><span>{t(`script_${body}`)}</span>
          <Textarea rows={1} value={row[body] ?? ""} placeholder={t("script_edit")}
            onChange={e => edit({ [body]: e.target.value })}/>
        </label>
      )}
      {(kind === "video_units" || kind === "scenes") && (active || Boolean(row.voiceover?.trim())) && (
        <label className="sb-field"><span>{t("shots_voiceover_label")}</span>
          <Textarea rows={1} aria-label={t("script_voiceover")} value={row.voiceover ?? ""}
            placeholder={t("shots_voiceover_placeholder")}
            onChange={e => edit({ voiceover: e.target.value })}/>
        </label>
      )}
      {cast && <>
        <div className="sb-fold" inert={active} aria-hidden={active}>
          <div className="sb-field">
            <span>{t("script_visual")} / {t("script_camera")}</span>
            <p className="truncate px-1.5 text-sm text-muted-foreground">
              {[row.image_prompt, row.video_prompt ? humanizePromptText(row.video_prompt, { formatMentions: false }) : null].filter(Boolean).join(" · ") || "—"}
            </p>
          </div>
        </div>
        <div className="sb-fold" inert={!active}>
          <ShotPresence className="sb-prompts">
            {active && (["image_prompt", "video_prompt"] as const).map(field =>
              field === "video_prompt" ? (
                <div key={field} className="sb-field">
                  <span>{t("script_camera")}</span>
                  <RichPromptEditor
                    value={row.video_prompt ?? ""}
                    onChange={(next) => edit({ video_prompt: next || null })}
                    lookup={lookup}
                    characterOptions={candidates?.character}
                    enableMentions={false}
                    enableSpeech={kind !== "segments"}
                    projectName={projectName}
                    placeholder={t("script_video_prompt")}
                    ariaLabel={t("script_video_prompt")}
                    disabled={disabled}
                    variant="inline"
                  />
                </div>
              ) : (
                <div key={field} className="sb-field"><span>{t("script_visual")}</span>
                  <StoryboardPromptField kind={kind} value={row} patch={edit} disabled={disabled} />
                </div>
              ))}
          </ShotPresence>
        </div>
      </>}
      <footer className="mt-2 flex flex-wrap items-center gap-1.5">
        {refs.map(({ type, name }) => <button type="button" key={type + name} className="sb-chip"
          onClick={() => openFocus({ kind: "asset", asset_type: type, asset_id: name })}>@{name}</button>)}
        <details className="group/refs min-w-0 open:w-full" onToggle={e => setDetailsOpen(e.currentTarget.open)}>
          <summary className="inline-flex cursor-pointer list-none items-center gap-1 rounded-lg px-2 py-1 text-xs text-muted-foreground hover:bg-muted"><ChevronRight className="size-3 group-open/refs:rotate-90" />{t(cast ? "shots_assets" : "script_source_text")}</summary>
          {detailsOpen && <div className="mt-2 grid gap-2 text-xs @sm:grid-cols-2">
            {shotAssetFields(kind).map(({ key, label }) => <label key={key}>{t(label)}
              <NamesInput names={(row[key] as string[] | undefined) ?? []} placeholder={t("script_names")}
                onChange={names => edit({ [key]: names })} /></label>)}
            {kind !== "segments" && <ShotExcerpt value={row} patch={edit}/>}
            {kind === "shots" && <label>{t("script_section")}<Textarea rows={1} value={row.section ?? ""} onChange={e => edit({ section: e.target.value })}/></label>}
          </div>}
        </details>
      </footer>
      {actions}
    </article>
    <div className="sb-insert">
      <button type="button" disabled={dirty} onClick={() => action(id, "insert")}><Plus className="size-3"/>{t("script_insert")}</button>
    </div>
  </>;
});

export type { CardAction };
