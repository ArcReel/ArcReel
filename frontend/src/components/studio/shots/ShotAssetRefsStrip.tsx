import { useState } from "react";
import { useTranslation } from "react-i18next";
import { ArrowLeft, Check, Plus } from "lucide-react";
import { API } from "@/api";
import { ThumbnailPreviewGroup } from "@/components/shared/media/ThumbnailPreview";
import { ReferenceStripCard } from "./ReferenceStripCard";
import { changeShotAsset, removeShotAssetAndMentions, type deriveStoryboardReferenceSlots } from "./reference-slots";
import type { AssetKind } from "@/types/generation/reference-video";
import type { MaterialRecord } from "@/types/materials";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useProjectsStore } from "@/stores/projects-store";
import { episodeDisplayName, episodePosition } from "@/utils/episode-display";
import { formatReferenceName, normalizeAssetName } from "@/utils/reference-mentions";
import { useStudio, useStudioProject } from "../studio-context";
import { shotAssetFields, type Kind, type Shot } from "../script/content";
import { CharacterViewPicker } from "./CharacterViewPicker";
import { MaterialPickerDialog } from "../materials/MaterialPickerDialog";
import { useShotRead } from "./episode-shots";
import { ShotReferencePicker, type useReferenceShots } from "./ShotReferencePicker";

const action = "h-6 rounded-full px-2 text-xs text-muted-foreground hover:text-foreground";
const segment = "h-7 flex-1 rounded-full px-2 text-xs font-medium text-muted-foreground hover:text-foreground aria-pressed:bg-background aria-pressed:text-foreground aria-pressed:shadow-2xs";

export function ShotAssetRefsStrip({ id, kind, value, patch, disabled, extra, setExtra, model, linkedChoices, materialsLoading }: {
  model: ReturnType<typeof deriveStoryboardReferenceSlots>;
  linkedChoices: ReturnType<typeof useReferenceShots>;
  materialsLoading?: boolean;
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
  const [picker, setPicker] = useState<"assets" | "shots" | "materials" | null>(null);
  const shots = useShotRead().shots;
  const previous = shots[shots.findIndex((shot) => shot.id === id) - 1];
  const current = location.episode!;
  const reference = value.shot_reference;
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
  const groups = shotAssetFields(kind).map(field => ({
    ...field, options: model.candidates[field.type] ?? [], names: (value[field.key] as string[] | undefined) ?? [],
  }));
  const toggle = (type: AssetKind, name: string, add: boolean) => {
    patch(add ? changeShotAsset(kind, value, { type, name }, true) : removeShotAssetAndMentions(kind, value, { type, name }));
  };
  const focusClass = "focus-ring min-w-0 rounded hover:text-primary";
  const results = groups.map(({ options, ...group }) => ({
    ...group, options: options.filter(({ name }) => name.toLowerCase().includes(query.toLowerCase())),
  })).filter(({ options }) => options.length);
  return <section aria-label={t("shots_references")} className="space-y-1.5">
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
                {options.map(({ name, imagePath: path }) => {
                  const selected = names.some((n) => normalizeAssetName(n) === normalizeAssetName(name));
                  return <Button key={name} variant="ghost" size="sm" aria-pressed={selected} className="w-full justify-start text-xs" disabled={disabled}
                    onClick={() => toggle(type, name, !selected)}>
                    {path && <img alt="" className="size-5 rounded-md object-cover" src={API.getFileUrl(location.project, path, fingerprint(path), { width: 160 })} />}
                    <span className="truncate">{name}</span>{selected && <Check className="ml-auto size-3.5 text-primary" />}
                  </Button>;
                })}
              </div>)}
            </div>
          </>}
      </PopoverContent>
      <ThumbnailPreviewGroup side="top">
        <ol className="flex flex-wrap items-center gap-1.5 empty:hidden">
          {model.slots.map(slot => {
            const { name, imagePath, slotIndex: index } = slot;
            const common = { projectName: location.project, disabled };
            const removeLabel = `${t("mat_remove_reference")} · ${name}`;
            if (slot.kind === "continuity") {
              if (!reference) return null;
              const displayName = `${continuity} · ${name}`;
              return <ReferenceStripCard key="continuity" {...common} item={{ index, imagePath, displayName, kind: slot.kind }}
                muted={linkedChoices === undefined}
                status={linkedChoices === undefined ? t("studio_script_loading") : !imagePath ? warning : undefined}
                renderName={label => <PopoverTrigger data-shot-reference="" disabled={disabled} className={focusClass}
                  title={`${episodeDisplayName(episodes, reference.episode, t, true)} · ${name}`}>{label}</PopoverTrigger>}
                remove={{ label: t("shot_reference_clear"), action: () => patch({ shot_reference: null }) }} />;
            }
            if (slot.kind === "material") {
              const missing = !imagePath;
              return <ReferenceStripCard key={slot.id} {...common} item={{ index, imagePath, displayName: name, kind: slot.kind }}
                muted={missing && !!materialsLoading}
                status={missing ? t(materialsLoading ? "common:loading" : "edit_clip_status_missing") : undefined}
                remove={{ label: removeLabel, action: () => slot.temporary
                  ? setExtra(extra.filter(item => item.id !== slot.id))
                  : patch({ extra_reference_materials: (value.extra_reference_materials as string[]).filter(id => id !== slot.id) }) }} />;
            }
            const type = slot.kind;
            return <ReferenceStripCard key={JSON.stringify([type, name, imagePath])} {...common}
              item={{ index, imagePath, displayName: formatReferenceName(name), kind: slot.status === "unknown" ? "unknown" : type }}
              muted={slot.status === "text"}
              status={slot.status === "text" ? t("shots_text_only") : slot.status === "missing" ? t("shots_missing_sheet") : undefined}
              renderName={label => <button type="button" className={focusClass}
                onClick={() => openFocus({ kind: "asset", asset_type: type, asset_id: name })}>{label}</button>}
              picker={slot.source && <CharacterViewPicker name={name} source={slot.source} selection={value.reference_views}
                disabled={disabled} onChange={reference_views => patch({ reference_views })} />}
              remove={{ label: removeLabel, action: () => toggle(type, name, false) }} />;
          })}
        </ol>
      </ThumbnailPreviewGroup>
    </Popover>
    {picker === "materials" && <MaterialPickerDialog projectName={location.project} purpose="extra_ref" multiple
      onClose={() => setPicker(null)} onPick={(items) => {
        if (!items.every((item): item is MaterialRecord => "id" in item)) throw new Error(t("mat_invalid"));
        const persisted = new Set((value.extra_reference_materials as string[] | undefined) ?? []);
        setExtra([...new Map([...extra, ...items].filter(item => !persisted.has(item.id)).map(item => [item.id, item])).values()]);
      }} />}
  </section>;
}
