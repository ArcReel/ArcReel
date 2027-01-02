import { useState } from "react";
import { useTranslation } from "react-i18next";
import { ArrowLeft, Check, Plus, X } from "lucide-react";
import { API } from "@/api";
import { materialUrl } from "@/api/materials";
import type { MaterialRecord } from "@/types/materials";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useProjectsStore } from "@/stores/projects-store";
import { episodeDisplayName, episodePosition } from "@/utils/episode-display";
import { characterReferenceForms, sceneReferenceForms, normalizeAssetName } from "@/utils/reference-mentions";
import { useStudio, useStudioProject } from "../studio-context";
import { shotAssetFields, type Kind, type Shot } from "../script/content";
import { CharacterViewPicker } from "./CharacterViewPicker";
import { selectedViews, setViews, useViewSources, type ViewSource } from "./shot-views";
import { NamesInput } from "../script/ShotForm";
import { MaterialPickerDialog } from "../materials/MaterialPickerDialog";
import { useShotRead } from "./episode-shots";
import { ShotReferencePicker, useReferenceShots } from "./ShotReferencePicker";

const action = "h-6 rounded-full px-2 text-xs text-muted-foreground hover:text-foreground";
const chip = "inline-flex h-7 max-w-full items-center gap-1.5 rounded-full border border-border/50 bg-background/85 pl-1.5 text-xs";
const thumbnail = "size-5 shrink-0 rounded-full object-cover";
const warningDot = <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-warn" />;
const segment = "h-7 flex-1 rounded-full px-2 text-xs font-medium text-muted-foreground hover:text-foreground aria-pressed:bg-background aria-pressed:text-foreground aria-pressed:shadow-2xs";

export function ShotAssetRefsStrip({ id, kind, value, patch, disabled, extra, setExtra }: {
  id: string;
  extra: MaterialRecord[];
  setExtra: (items: MaterialRecord[]) => void;
  kind: Kind; value: Shot; patch: (next: Shot) => void; disabled: boolean;
}) {
  const { t } = useTranslation("dashboard");
  const { location, openFocus } = useStudio();
  const project = useStudioProject();
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);
  const [query, setQuery] = useState("");
  const [raw, setRaw] = useState(false);
  const [picker, setPicker] = useState<"assets" | "shots" | "materials" | null>(null);
  const shots = useShotRead().shots;
  const previous = shots[shots.findIndex((shot) => shot.id === id) - 1];
  const current = location.episode!;
  const reference = value.shot_reference;
  const linkedChoices = useReferenceShots(reference?.episode ?? null);
  const linked = linkedChoices?.find((shot) => shot.id === reference?.shot_id);
  const episodes = project?.episodes ?? [];
  const position = reference && episodePosition(episodes, reference.episode);
  const episodeLabel = position == null ? t("common:episode_unlisted_name") : t("common:episode_position_name", { position });
  const continuity = reference?.episode === current ? t("shot_reference_continuity") : `${t("shot_reference_continuity")} · ${episodeLabel}`;
  const warning = linkedChoices === null ? t("common:load_failed")
    : t(linked ? "workflow:problem_shot_reference_image_missing" : "workflow:problem_shot_reference_missing");
  const choose = (episode: number, shot_id: string) => {
    patch({ shot_reference: { episode, shot_id } });
    setPicker(null);
  };
  const sources = useViewSources(location.project, project?.characters);
  const groups = shotAssetFields(kind).map(({ key, label, type }) => {
    const options: { name: string; path?: string; source?: ViewSource }[] = type === "character" ? characterReferenceForms(project?.characters).map((form) => ({
      name: form.name, path: form.asset.character_sheet, source: sources.get(normalizeAssetName(form.name)),
    })) : type === "scene" ? sceneReferenceForms(project?.scenes).map((form) => ({
      name: form.name, path: form.asset.scene_sheet,
    }))
      : type === "prop" ? Object.entries(project?.props ?? {}).map(([name, row]) => ({ name, path: row.prop_sheet }))
      : Object.entries(project?.products ?? {}).map(([name, row]) => ({ name, path: row.product_sheet }));
    return { key, label, type, options, names: (value[key] as string[] | undefined) ?? [] } as const;
  });
  const updateNames = (key: string, type: string, names: string[], next: string[]) => {
    let selection = value.reference_views;
    if (type === "character" && selection) {
      const kept = new Set(next.map(normalizeAssetName));
      for (const name of names) {
        if (!kept.has(normalizeAssetName(name))) selection = setViews(selection, name, ["front"]);
      }
    }
    patch({ [key]: next, ...(selection !== value.reference_views && { reference_views: selection }) });
  };
  const results = groups.map(({ options, ...group }) => ({
    ...group, options: options.filter(({ name }) => name.toLowerCase().includes(query.toLowerCase())),
  })).filter(({ options }) => options.length);
  return <section aria-label={t("shots_references")} className="space-y-2 border-t border-border/50 pt-2.5">
    <Popover open={picker === "assets" || picker === "shots"} onOpenChange={(open, details) => {
      if (open) {
        setQuery("");
        setPicker(details.trigger?.hasAttribute("data-shot-reference") ? "shots" : "assets");
      } else setPicker(null);
    }}>
      <div className="@container flex items-center justify-between gap-1">
        <span className="truncate text-xs font-medium text-muted-foreground">{t("shots_references")}</span>
        <div className="flex items-center gap-0.5">
          {!reference && previous && <Button size="xs" variant="ghost" className={action} disabled={disabled}
            aria-label={t("shot_reference_previous_short")} title={`${t("shot_reference_previous")} · ${previous.id}`}
            onClick={() => choose(current, previous.id)}>
            <ArrowLeft aria-hidden /><span className="@max-[22rem]:[&:lang(ru)]:sr-only @max-[19rem]:[&:lang(vi)]:sr-only">{t("shot_reference_previous_short")}</span>
          </Button>}
          <PopoverTrigger render={<Button size="xs" variant="ghost" className={action} disabled={disabled} aria-label={t("shots_add_reference")} />}>
            <Plus aria-hidden />{t("common:add")}
          </PopoverTrigger>
          <Button size="xs" variant="ghost" className={`${action} aria-pressed:bg-primary/10 aria-pressed:text-primary`}
            disabled={disabled} aria-pressed={raw} onClick={() => setRaw(!raw)}>{t("shots_raw")}</Button>
        </div>
      </div>
      <PopoverContent align="end" className="glass-surface w-72 gap-2 rounded-xl p-2" aria-label={t("shots_add_reference")}>
        <div role="group" aria-label={t("shots_references")} className="flex shrink-0 gap-0.5 rounded-full bg-muted p-0.5">
          <button type="button" className={segment} aria-pressed={picker === "assets"} onClick={() => setPicker("assets")}>{t("mat_assets")}</button>
          <button type="button" className={segment} aria-pressed={picker === "shots"} onClick={() => setPicker("shots")}>{t("shot_reference_shots")}</button>
          <button type="button" className={segment} aria-haspopup="dialog" disabled={disabled} onClick={() => setPicker("materials")}>{t("shot_reference_materials")}</button>
        </div>
        {picker === "shots" ? <ShotReferencePicker id={id} reference={reference} previous={previous} choose={choose} disabled={disabled} />
          : <>
            <Input value={query} onChange={(e) => setQuery(e.target.value)} aria-label={t("shots_find_asset")} placeholder={t("shots_find_asset")} className="h-8 text-xs" />
            <div className="max-h-60 overflow-y-auto overscroll-contain">
              {!results.length && <p className="p-2 text-xs text-muted-foreground">{t("mat_empty")}</p>}
              {results.map(({ key, label, names, options, type }) => <div key={key} className="mb-1">
                <p className="px-2 py-1 text-[11px] font-medium text-muted-foreground">{t(label)}</p>
                {options.map(({ name, path }) => {
                  const selected = names.some((n) => normalizeAssetName(n) === normalizeAssetName(name));
                  return <Button key={name} variant="ghost" size="sm" aria-pressed={selected} className="w-full justify-start text-xs" disabled={disabled}
                    onClick={() => updateNames(key, type, names, selected ? names.filter((n) => normalizeAssetName(n) !== normalizeAssetName(name)) : [...names, name])}>
                    {path && <img alt="" className="size-5 rounded-md object-cover" src={API.getFileUrl(location.project, path, fingerprint(path), { width: 160 })} />}
                    <span className="truncate">{name}</span>{selected && <Check className="ml-auto size-3.5 text-primary" />}
                  </Button>;
                })}
              </div>)}
            </div>
          </>}
      </PopoverContent>
      <div className="flex flex-wrap items-center gap-1.5 empty:hidden">
        {groups.map(({ key, names, type, options }) => names.map((name) => {
          const asset = options.find((option) => normalizeAssetName(name) === normalizeAssetName(option.name));
          const source = asset?.source;
          const path = source ? selectedViews(name, source, value.reference_views)[0]?.path : asset?.path;
          return <div key={key + name} className={`${chip} pr-0.5 hover:border-border`}>
            <button type="button" className="inline-flex h-full min-w-0 items-center gap-1.5 rounded-full pr-1.5 hover:bg-accent"
              onClick={() => openFocus({ kind: "asset", asset_type: type, asset_id: asset?.name ?? name })}>
              {path ? <img alt="" className={thumbnail} src={API.getFileUrl(location.project, path, fingerprint(path), { width: 160 })} /> : warningDot}
              <span className="truncate font-medium text-foreground">{name}</span>
              {!asset?.path && <span className="shrink-0 text-[11px] text-warn">{t("shots_missing_sheet")}</span>}
            </button>
            {source && <CharacterViewPicker name={name} source={source} selection={value.reference_views} disabled={disabled}
              onChange={(reference_views) => patch({ reference_views })} />}
          </div>;
        }))}
        {reference && <>
          <span className={`${chip} pr-0.5 hover:border-border`}>
            <PopoverTrigger data-shot-reference="" disabled={disabled}
              className="inline-flex h-full min-w-0 items-center gap-1.5 rounded-full hover:text-primary"
              title={`${episodeDisplayName(episodes, reference.episode, t, true)} · ${reference.shot_id}`}>
              {linkedChoices === undefined ? <span aria-hidden className="size-5 shrink-0 rounded-full bg-muted" />
                : linked?.image ? <img alt="" className={thumbnail} src={API.getFileUrl(location.project, linked.image, fingerprint(linked.image), { width: 160 })} /> : warningDot}
              <span className="truncate text-muted-foreground">{continuity} ·</span>{" "}
              <span className="shrink-0 font-medium">{reference.shot_id}</span>
            </PopoverTrigger>
            <Button variant="ghost" size="icon-xs" className="rounded-full text-muted-foreground" disabled={disabled}
              aria-label={t("shot_reference_clear")} onClick={() => patch({ shot_reference: null })}><X /></Button>
          </span>
          {linkedChoices === undefined ? <span role="status" className="text-[11px] text-muted-foreground">{t("studio_script_loading")}</span>
            : !linked?.image && <span role="status" className="text-[11px] text-warn">{warning}</span>}
        </>}
        {extra.map((item) => <span key={item.id} className={`${chip} pr-0.5`} title={item.name}>
          <img alt="" className={thumbnail} src={materialUrl(location.project, item, 160)} />
          <span className="truncate font-medium">{item.name}</span>
          <Button variant="ghost" size="icon-xs" className="rounded-full text-muted-foreground" disabled={disabled}
            aria-label={`${t("mat_remove_reference")} · ${item.name}`} onClick={() => setExtra(extra.filter((entry) => entry.id !== item.id))}><X /></Button>
        </span>)}
      </div>
    </Popover>
    {picker === "materials" && <MaterialPickerDialog projectName={location.project} purpose="extra_ref" multiple
      onClose={() => setPicker(null)} onPick={(items) => {
        if (!items.every((item): item is MaterialRecord => "id" in item)) throw new Error(t("mat_invalid"));
        setExtra([...new Map([...extra, ...items].map((item) => [item.id, item])).values()]);
      }} />}
    {raw && groups.map(({ key, label, names, type }) => <label key={key} className="grid gap-1 text-xs">
      {t(label)}<NamesInput names={names} placeholder={t("script_names")} onChange={(next) => updateNames(key, type, names, next)} />
    </label>)}
  </section>;
}
