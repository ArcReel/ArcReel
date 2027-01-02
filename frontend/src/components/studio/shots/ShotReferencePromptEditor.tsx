import { useMemo, useState } from "react";
import { Mic } from "lucide-react";
import { useTranslation } from "react-i18next";
import { ReferenceStripCard } from "./ReferenceStripCard";
import { CharacterViewPicker } from "./CharacterViewPicker";
import { removeMentionTokens } from "./reference-slots";
import { selectedViews, setViews, useViewSources, type ViewSource } from "./shot-views";
import type { ReferenceViews } from "@/types/assets/asset-sheet";
import { buildMentionCandidates } from "./ShotMentionPicker";
import { RichPromptEditor } from "./RichPromptEditor";
import { ASSET_COLORS } from "@/utils/asset-colors";
import {
  buildMentionLookup,
  extractMentions,
  formatReferenceName,
  lineSpeechMarks,
  normalizeAssetName,
  splitDerivativeReference,
  splitScriptLines,
} from "@/utils/reference-mentions";
import { useProjectsStore } from "@/stores/projects-store";
import { API } from "@/api";
import { PromptPreview } from "@/components/studio/shared/PromptPreview";
import {
  buildProjectThumbnailPreview,
  ThumbnailPreviewButton,
  ThumbnailPreviewGroup,
} from "@/components/shared/media/ThumbnailPreview";
import type { AssetKind, ReferenceVideoUnit } from "@/types/generation/reference-video";

export interface ShotReferencePromptEditorProps {
  unit: Pick<ReferenceVideoUnit, "unit_id" | "source_text" | "pending_authoring"> & { duration_seconds?: number | null };
  label?: string;
  projectName: string;
  episode: number;
  value: string;
  onChange: (next: string) => void;
  referenceViews?: ReferenceViews | null;
  onReferenceViewsChange?: (next: ReferenceViews | null) => void;
  beforePreview?: () => Promise<boolean>;
  dirty?: boolean;
  saving?: boolean;
  disabled?: boolean;
}

function ReferencePreviewImage({ projectName, path, name }: { projectName: string; path: string; name: string }) {
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint(path));
  const previewItem = buildProjectThumbnailPreview({
    projectName,
    path,
    fingerprint,
    title: name,
  });
  return (
    <ThumbnailPreviewButton
      item={previewItem}
      className="flex h-12 w-16 shrink-0 items-center justify-center overflow-hidden rounded-sm border border-border/50 bg-muted/30 hover:border-input hover:ring-2 hover:ring-ring"
    >
      <img
        src={previewItem.thumbSrc}
        alt={name}
        className="size-full object-contain"
      />
    </ThumbnailPreviewButton>
  );
}

export function PromptPreviewReferences({
  projectName,
  references,
}: {
  projectName: string;
  references: Array<{ path: string; name: string }>;
}) {
  const { t } = useTranslation("dashboard");
  return (
    <section aria-label={t("reference_prompt_preview_images")} className="mt-2">
      <h3 className="mb-2 text-xs text-muted-foreground">{t("reference_prompt_preview_images")}</h3>
      {references.length ? (
        <ThumbnailPreviewGroup side="top">
          <ol className="space-y-2">
            {references.map((reference, index) => (
              <li key={`${reference.path}-${index}`} className="flex items-center gap-3 text-xs text-subtle-foreground">
                <ReferencePreviewImage projectName={projectName} path={reference.path} name={reference.name} />
                <span>{t("reference_prompt_preview_image", { index: index + 1, name: reference.name })}</span>
              </li>
            ))}
          </ol>
        </ThumbnailPreviewGroup>
      ) : (
        <p className="text-xs text-muted-foreground">{t("reference_prompt_preview_no_images")}</p>
      )}
    </section>
  );
}

interface DerivedReferenceItem {
  index: number;
  name: string;
  displayName: string;
  kind: AssetKind | "unknown";
  imagePath: string | null;
  source?: ViewSource;
}

function CurrentReferencesStrip({
  items,
  offscreenSpeakers,
  projectName,
  referenceViews,
  onReferenceViewsChange,
  onRemove,
  disabled,
}: Pick<ShotReferencePromptEditorProps, "referenceViews" | "onReferenceViewsChange" | "disabled"> & {
  items: DerivedReferenceItem[];
  offscreenSpeakers: string[];
  projectName: string;
  onRemove?: (item: DerivedReferenceItem) => void;
}) {
  const { t } = useTranslation("dashboard");

  if (items.length === 0 && offscreenSpeakers.length === 0) return null;

  if (items.length === 0) {
    return (
      <div className="mb-2 flex shrink-0 flex-wrap items-center gap-1.5">
        <span data-testid="offscreen-voices-badge" className="ar-voice-chip">
          <Mic aria-hidden className="size-3 shrink-0 opacity-80" />
          {t("reference_editor_offscreen_voices", { names: offscreenSpeakers.join("、") })}
        </span>
      </div>
    );
  }

  return (
    <section
      aria-label={t("reference_editor_current_refs_label")}
      className="mb-2 shrink-0 space-y-1.5"
    >
      <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
        <span className="font-medium">{t("reference_editor_current_refs_label")}</span>
        <span className="num rounded-full bg-background/85 px-1.5 py-0.2 text-[11px] font-medium">{items.length}</span>
        {offscreenSpeakers.length > 0 && (
          <span data-testid="offscreen-voices-badge" className="ar-voice-chip ml-auto">
            <Mic aria-hidden className="size-3 shrink-0 opacity-80" />
            {t("reference_editor_offscreen_voices", { names: offscreenSpeakers.join("、") })}
          </span>
        )}
      </div>
      <ThumbnailPreviewGroup side="top">
        <ol className="relative flex flex-wrap items-center gap-1.5">
          {items.map((item) => (
            <ReferenceStripCard
              key={JSON.stringify([item.name, item.index])}
              item={item}
              disabled={disabled}
              picker={item.source && onReferenceViewsChange && <CharacterViewPicker name={item.name} source={item.source}
                selection={referenceViews} onChange={onReferenceViewsChange} disabled={disabled} />}
              remove={onRemove && {
                label: `${t("mat_remove_reference")} · ${item.name}`,
                action: () => onRemove(item),
              }}
              projectName={projectName}
            />
          ))}
        </ol>
      </ThumbnailPreviewGroup>
    </section>
  );
}

export function ShotReferencePromptEditor({
  unit,
  label,
  projectName,
  episode,
  value,
  onChange,
  beforePreview,
  referenceViews,
  onReferenceViewsChange,
  dirty,
  saving,
  disabled = false,
}: ShotReferencePromptEditorProps) {
  const { t } = useTranslation("dashboard");
  const currentText = value;
  const [activeMentionQuery, setActiveMentionQuery] = useState<string | null>(null);
  const project = useProjectsStore((s) => s.currentProjectData);
  const lookup = useMemo(() => buildMentionLookup(project), [project]);

  const candidates = useMemo(() => buildMentionCandidates(project), [project]);

  const mentionedNames = useMemo(() => {
    const raw = extractMentions(currentText);
    if (!activeMentionQuery) return raw;
    const activeKey = normalizeAssetName(activeMentionQuery.trim());
    if (!activeKey || Object.hasOwn(lookup, activeKey)) return raw;
    return raw.filter((name) => name !== activeKey);
  }, [activeMentionQuery, currentText, lookup]);

  const offscreenSpeakers = useMemo(() => {
    const visualCharacters = new Set(
      mentionedNames
        .filter((name) => lookup[name] === "character")
        .map((name) => normalizeAssetName(splitDerivativeReference(name)[0])),
    );
    const seen = new Set<string>();
    const names: string[] = [];
    for (const line of splitScriptLines(currentText)) {
      for (const mark of lineSpeechMarks(line)) {
        const base = normalizeAssetName(mark.speaker);
        if (!base || seen.has(base) || visualCharacters.has(base)) continue;
        if (lookup[base] !== "character") continue;
        seen.add(base);
        names.push(mark.speaker);
      }
    }
    return names;
  }, [currentText, lookup, mentionedNames]);

  const unknownMentions = useMemo(
    () => mentionedNames.filter((name) => !Object.hasOwn(lookup, name)),
    [lookup, mentionedNames],
  );

  const sources = useViewSources(projectName, project?.characters);
  const currentReferences: DerivedReferenceItem[] = useMemo(() => {
    const items: DerivedReferenceItem[] = [];
    for (const name of mentionedNames) {
      const kind = Object.hasOwn(lookup, name) ? lookup[name] : "unknown";
      const candidate =
        kind === "unknown"
          ? undefined
          : candidates[kind].find((item) => normalizeAssetName(item.name) === name);
      const source = kind === "character" ? sources.get(name) : undefined;
      const paths = source ? selectedViews(name, source, referenceViews).map(({ path }) => path)
        : candidate?.originals?.length ? candidate.originals : [candidate?.imagePath ?? null];
      paths.forEach((imagePath, index) => {
        items.push({ index: items.length + 1, name, displayName: formatReferenceName(name), kind, imagePath,
          source: index === 0 ? source : undefined });
      });
    }
    return items;
  }, [mentionedNames, candidates, lookup, referenceViews, sources]);

  const slotIndexByName = useMemo(() => {
    const map = new Map<string, number>();
    for (const item of currentReferences) {
      if (item.kind !== "unknown" && !map.has(item.name)) map.set(item.name, item.index);
    }
    return map;
  }, [currentReferences]);

  const handleRemoveReference = (item: DerivedReferenceItem) => {
    const nextText = removeMentionTokens(currentText, item.name);
    if (nextText !== currentText) onChange(nextText);
    if (item.kind === "character" && referenceViews && onReferenceViewsChange) {
      onReferenceViewsChange(setViews(referenceViews, item.name, ["front"]));
    }
  };

  return (
    <div className="flex flex-1 flex-col">
      <div className="mb-1 flex flex-wrap items-center justify-end gap-1 text-xs text-muted-foreground">
        {label && <span className="mr-auto text-sm font-medium text-foreground">{label}</span>}
        <div className="flex items-center gap-2">
          <PromptPreview
            title={t("reference_prompt_preview_title")}
            beforeOpen={dirty ? beforePreview : undefined}
            saveFirst={dirty}
            disabled={saving}
            load={(signal) => API.previewReferenceUnitPrompt(projectName, episode, unit.unit_id, currentText, { signal, reference_views: referenceViews })}
            renderExtra={(result) =>
              result.text ? (
                <PromptPreviewReferences projectName={projectName} references={result.references} />
              ) : null
            }
          />
          {unit.duration_seconds !== undefined && (
            <span className="tabular-nums">
              {unit.duration_seconds == null
                ? t("script_untimed")
                : t("reference_editor_unit_meta", { duration: unit.duration_seconds })}
            </span>
          )}
        </div>
      </div>

      {unit.pending_authoring === true && (
        <div role="status" className="mb-2 shrink-0 rounded-lg border border-border/50 bg-warn/5 px-3 py-2 text-xs text-subtle-foreground">
          {t("reference_editor_pending_authoring_hint")}
        </div>
      )}

      <CurrentReferencesStrip
        items={currentReferences}
        referenceViews={referenceViews}
        onReferenceViewsChange={onReferenceViewsChange}
        onRemove={handleRemoveReference}
        disabled={disabled || saving}
        offscreenSpeakers={offscreenSpeakers}
        projectName={projectName}
      />

      <RichPromptEditor
        value={currentText}
        onChange={onChange}
        onActiveQueryChange={setActiveMentionQuery}
        lookup={lookup}
        candidates={candidates}
        slotIndexByName={slotIndexByName}
        enableMentions
        projectName={projectName}
        placeholder={t(label ? "shots_manuscript_hint" : "reference_editor_placeholder")}
        ariaLabel={label ?? t("reference_editor_aria_name")}
        ariaDescribedBy={unknownMentions.length > 0 ? "reference-editor-unknown-desc" : undefined}
        disabled={disabled}
      />

      {unit.source_text && (
        <details className="mt-3 text-xs text-muted-foreground">
          <summary className="cursor-pointer font-medium">
            {t("detail_section_source_text")} · {t("detail_source_text_readonly_hint")}
          </summary>
          <p className="mt-2 border-l-2 pl-3 leading-relaxed whitespace-pre-wrap">{unit.source_text}</p>
        </details>
      )}

      {unknownMentions.length > 0 && (
        <div
          id="reference-editor-unknown-desc"
          role="status"
          aria-live="polite"
          className="mt-2 flex flex-wrap gap-1 wrap-anywhere"
        >
          <span className="sr-only">{t("reference_editor_unknown_mentions_label")}: </span>
          {unknownMentions.map((name) => {
            const palette = ASSET_COLORS.unknown;
            return (
              <span
                key={name}
                className={`rounded-sm border px-2 py-0.5 text-xs ${palette.textClass} ${palette.bgClass} ${palette.borderClass}`}
              >
                {t("reference_editor_unknown_mention", { name })}
              </span>
            );
          })}
        </div>
      )}
    </div>
  );
}
