import { Fragment, useCallback, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { AlertTriangle, ImageOff } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { MENTION_PICKER_DEFAULT_ID, MentionPicker, type MentionCandidate } from "./MentionPicker";
import { ASSET_COLORS, assetColor } from "./asset-colors";
import { useUnitPromptHighlight, type Token } from "@/hooks/useUnitPromptHighlight";
import {
  buildMentionLookup,
  characterReferenceForms,
  extractMentions,
  formatReferenceName,
  MENTION_RE,
  normalizeAssetName,
} from "@/utils/reference-mentions";
import { useProjectsStore } from "@/stores/projects-store";
import { API } from "@/api";
import { PromptPreviewButton } from "@/components/shared/PromptPreviewButton";
import { SourceTextReadonly } from "@/components/shared/SourceTextReadonly";
import {
  buildProjectThumbnailPreview,
  ThumbnailPreviewButton,
  ThumbnailPreviewGroup,
} from "@/components/shared/media/ThumbnailPreview";
import { TruncatedText } from "@/components/shared/TruncatedText";
import type { AssetKind, ReferenceVideoUnit } from "@/types/generation/reference-video";

const MENTION_SPAN_CLASS = "rounded-sm";

const EDITOR_LAYER_CLASS = "p-3 font-sans text-sm leading-6 [scrollbar-gutter:stable]";

function renderHighlightedTokens(
  tokens: Token[],
  caretOffset: number | null,
  setAnchorEl: (el: HTMLSpanElement | null) => void,
  voiceoverLabel: string,
): ReactNode {
  const out: ReactNode[] = [];
  let acc = 0;
  const anchorEl = caretOffset !== null ? (
    <span
      key="__caret_anchor__"
      ref={setAnchorEl}
      aria-hidden="true"
      className="inline-block h-[1em] w-0 align-baseline"
    />
  ) : null;

  const renderPiece = (tk: Token, sliceText: string, key: string): ReactNode => {
    if (sliceText.length === 0) return null;
    if (tk.kind === "mention") {
      const palette = assetColor(tk.assetKind);
      return (
        <span key={key} className={`${MENTION_SPAN_CLASS} ${palette.textClass} ${palette.bgClass}`}>
          {sliceText}
        </span>
      );
    }
    if (tk.kind === "speech") {
      const palette = assetColor(tk.speakerKind);
      return (
        <span
          key={key}
          className={`${MENTION_SPAN_CLASS} bg-foreground/5 ${tk.speaker ? palette.textClass : ""}`}
          title={tk.speaker || voiceoverLabel}
        >
          {sliceText}
        </span>
      );
    }
    return <span key={key}>{sliceText}</span>;
  };

  let inserted = false;
  tokens.forEach((tk, i) => {
    const nextAcc = acc + tk.text.length;
    if (!inserted && caretOffset !== null && caretOffset >= acc && caretOffset <= nextAcc) {
      const local = caretOffset - acc;
      // react-doctor-disable-next-line react-doctor/no-array-index-as-key -- 正文按位置切出的着色片段，只读、无状态，位置即身份
      out.push(<Fragment key={`pre-${i}`}>{renderPiece(tk, tk.text.slice(0, local), `pre-${i}`)}</Fragment>);
      if (anchorEl) out.push(anchorEl);
      // react-doctor-disable-next-line react-doctor/no-array-index-as-key -- 同上：光标后半段的着色片段
      out.push(<Fragment key={`post-${i}`}>{renderPiece(tk, tk.text.slice(local), `post-${i}`)}</Fragment>);
      inserted = true;
    } else {
      // react-doctor-disable-next-line react-doctor/no-array-index-as-key -- 同上：完整的着色片段
      out.push(<Fragment key={`t-${i}`}>{renderPiece(tk, tk.text, `t-${i}`)}</Fragment>);
    }
    acc = nextAcc;
  });
  if (!inserted && anchorEl && caretOffset !== null && caretOffset >= acc) {
    out.push(anchorEl);
  }
  return out;
}

export interface ReferenceVideoCardProps {
  unit: Pick<ReferenceVideoUnit, "unit_id" | "source_text" | "pending_authoring"> & { duration_seconds?: number | null };
  label?: string;
  projectName: string;
  episode: number;
  value: string;
  onChange: (next: string) => void;
  beforePreview?: () => Promise<boolean>;
  dirty?: boolean;
  saving?: boolean;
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

function PromptPreviewReferences({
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
              // react-doctor-disable-next-line react-doctor/no-array-index-as-key -- 预览结果整份替换、只读，同一张参考图可出现多次，行内无状态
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
}

type ReferenceItemVariant = "ready" | "missing" | "unknown";

const REFERENCE_ITEM_STYLES: Record<
  ReferenceItemVariant,
  {
    cardClass: string;
    placeholderClass: string;
    statusClass: string;
    nameClass: string;
    statusKey: "reference_editor_current_ref_unregistered" | "reference_editor_current_ref_no_image" | null;
  }
> = {
  ready: {
    cardClass: "border-border/60",
    placeholderClass: "",
    statusClass: "",
    nameClass: "text-foreground",
    statusKey: null,
  },
  missing: {
    cardClass: "border-warn/30 bg-warn/5",
    placeholderClass: "border-warn/40 bg-warn/10 text-warn",
    statusClass: "text-warn",
    nameClass: "text-foreground",
    statusKey: "reference_editor_current_ref_no_image",
  },
  unknown: {
    cardClass: "border-destructive/30 bg-destructive/5",
    placeholderClass: "border-destructive/40 bg-destructive/10 text-destructive",
    statusClass: "text-destructive",
    nameClass: "text-destructive",
    statusKey: "reference_editor_current_ref_unregistered",
  },
};

function CurrentReferenceListItem({
  item,
  projectName,
  fingerprint,
}: {
  item: DerivedReferenceItem;
  projectName: string;
  fingerprint: number | null;
}) {
  const { t } = useTranslation("dashboard");
  const [errorKey, setErrorKey] = useState<string | null>(null);
  const palette = assetColor(item.kind);
  const currentKey = item.imagePath ? `${item.imagePath}#${fingerprint ?? ""}` : null;
  const variant: ReferenceItemVariant =
    item.kind === "unknown"
      ? "unknown"
      : item.imagePath && errorKey !== currentKey
        ? "ready"
        : "missing";
  const styles = REFERENCE_ITEM_STYLES[variant];
  const indexLabel = t("reference_editor_current_ref_index", { index: item.index });
  const previewItem =
    variant === "ready" && item.imagePath
      ? buildProjectThumbnailPreview({
          projectName,
          path: item.imagePath,
          fingerprint,
          title: `${indexLabel} · ${item.displayName}`,
        })
      : null;

  return (
    <li className={cn("flex shrink-0 items-center gap-2 rounded-md border bg-card/80 px-2 py-1", styles.cardClass)}>
      {previewItem ? (
        <ThumbnailPreviewButton
          item={previewItem}
          className={cn(
            "size-8 shrink-0 overflow-hidden rounded-sm border hover:ring-2 hover:ring-ring",
            palette.borderClass,
          )}
        >
          <img
            src={previewItem.thumbSrc}
            alt={item.displayName}
            loading="lazy"
            decoding="async"
            onError={() => setErrorKey(currentKey)}
            className="size-full object-cover"
          />
        </ThumbnailPreviewButton>
      ) : (
        <span
          aria-hidden="true"
          className={cn(
            "flex size-8 shrink-0 items-center justify-center rounded-sm border border-dashed",
            styles.placeholderClass,
          )}
        >
          {variant === "unknown" ? <AlertTriangle className="size-3.5" /> : <ImageOff className="size-3.5" />}
        </span>
      )}
      <div className="flex min-w-0 flex-col">
        <div className="flex items-center gap-1.5 text-xs">
          <span className="num shrink-0 font-medium text-muted-foreground">{indexLabel}</span>
          {styles.statusKey && (
            <span className={cn("shrink-0 font-medium", styles.statusClass)}>{t(styles.statusKey)}</span>
          )}
        </div>
        <TruncatedText
          text={item.displayName}
          className={cn("max-w-32 text-xs font-medium", styles.nameClass)}
        />
      </div>
    </li>
  );
}

function CurrentReferencesStrip({
  items,
  projectName,
}: {
  items: DerivedReferenceItem[];
  projectName: string;
}) {
  const { t } = useTranslation("dashboard");
  const fingerprints = useProjectsStore((s) => s.assetFingerprints);

  if (items.length === 0) return null;

  return (
    <section
      aria-label={t("reference_editor_current_refs_label")}
      className="mb-2 shrink-0 rounded-lg border border-border/50 bg-muted/30 px-2.5 py-2"
    >
      <div className="mb-1.5 flex items-center gap-1.5 text-xs text-muted-foreground">
        <span className="font-medium">{t("reference_editor_current_refs_label")}</span>
        <span className="num">{items.length}</span>
      </div>
      <ThumbnailPreviewGroup side="top">
        <ol className="relative flex items-center gap-2 overflow-x-auto scroll-fade-x pb-0.5">
          {items.map((item) => (
            <CurrentReferenceListItem
              key={JSON.stringify([item.name, item.index])}
              item={item}
              projectName={projectName}
              fingerprint={item.imagePath ? (fingerprints[item.imagePath] ?? null) : null}
            />
          ))}
        </ol>
      </ThumbnailPreviewGroup>
    </section>
  );
}

export function ReferenceVideoCard({
  unit,
  label,
  projectName,
  episode,
  value,
  onChange,
  beforePreview,
  dirty,
  saving,
}: ReferenceVideoCardProps) {
  const { t } = useTranslation("dashboard");
  const taRef = useRef<HTMLTextAreaElement>(null);
  const preRef = useRef<HTMLPreElement>(null);
  const [anchorEl, setAnchorEl] = useState<HTMLSpanElement | null>(null);

  const currentText = value;

  const project = useProjectsStore((s) => s.currentProjectData);

  const lookup = useMemo(() => buildMentionLookup(project), [project]);

  const tokens = useUnitPromptHighlight(currentText, lookup);

  const voiceoverLabel = t("script_highlight_voiceover");

  const staticHighlightedNodes = useMemo(
    () => renderHighlightedTokens(tokens, null, () => {}, voiceoverLabel),
    [tokens, voiceoverLabel],
  );

  const unknownMentions = useMemo(() => {
    const seen = new Set<string>();
    const out: string[] = [];
    for (const tk of tokens) {
      if (tk.kind === "mention" && tk.assetKind === "unknown" && !seen.has(tk.name)) {
        seen.add(tk.name);
        out.push(tk.name);
      }
    }
    return out;
  }, [tokens]);

  const [pickerOpen, setPickerOpen] = useState(false);
  const [pickerQuery, setPickerQuery] = useState("");
  const [activeOptionId, setActiveOptionId] = useState<string | null>(null);
  const [atStart, setAtStart] = useState<number | null>(null);
  const mentionPreviewOpenRef = useRef(false);

  const candidates: Record<AssetKind, MentionCandidate[]> = useMemo(() => {
    const product = Object.entries(project?.products ?? {}).map(([name, product]) => ({
      name,
      imagePath: product.product_sheet || product.reference_images?.[0] || null,
      originals: product.product_sheet ? undefined : product.reference_images,
    }));
    const scene = Object.entries(project?.scenes ?? {}).map(([name, scene]) => ({ name, imagePath: scene.scene_sheet || null }));
    const prop = Object.entries(project?.props ?? {}).map(([name, prop]) => ({ name, imagePath: prop.prop_sheet || null }));
    const character = characterReferenceForms(project?.characters).map((form) => ({
      name: form.name,
      imagePath: form.asset.character_sheet ?? null,
    }));
    return { product, character, scene, prop };
  }, [project?.products, project?.characters, project?.scenes, project?.props]);

  const currentReferences: DerivedReferenceItem[] = useMemo(() => {
    const names = extractMentions(currentText);
    if (names.length === 0) return [];
    const items: DerivedReferenceItem[] = [];
    for (const name of names) {
      const kind = Object.hasOwn(lookup, name) ? lookup[name] : "unknown";
      const candidate = kind === "unknown" ? undefined : candidates[kind].find((item) => normalizeAssetName(item.name) === name);
      // 商品没有设定图时，每张原图在请求中各占一个位置。
      const paths = candidate?.originals?.length ? candidate.originals : [candidate?.imagePath ?? null];
      for (const imagePath of paths) {
        items.push({ index: items.length + 1, name, displayName: formatReferenceName(name), kind, imagePath });
      }
    }
    return items;
  }, [currentText, candidates, lookup]);

  const updatePickerFromCursor = useCallback((nextValue: string, cursor: number) => {
    let i = cursor - 1;
    while (i >= 0) {
      const ch = nextValue[i];
      if (ch === "@") {
        const prev = nextValue[i - 1];
        if (i === 0 || !/\w/.test(prev ?? "")) {
          const rawQuery = nextValue.slice(i + 1, cursor);
          const isWrapped = rawQuery.startsWith("[");
          if (!isWrapped && !/^[\p{L}\p{M}\p{N}_/]*$/u.test(rawQuery)) break;
          setAtStart(i);
          setPickerQuery(isWrapped ? rawQuery.slice(1) : rawQuery);
          setPickerOpen(true);
          return;
        }
        break;
      }
      if (ch === "]" || /\s/.test(ch)) break;
      i--;
    }
    setAtStart(null);
    setPickerOpen(false);
    setPickerQuery("");
  }, []);

  const composing = useRef(false);
  const handleChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const next = e.target.value;
    onChange(next);
    if (!composing.current) updatePickerFromCursor(next, e.target.selectionStart ?? next.length);
  };

  const handleCursorUpdate = (e: React.SyntheticEvent<HTMLTextAreaElement>) => {
    if (composing.current || ("key" in e && e.key === "Escape")) return;
    const ta = e.currentTarget;
    updatePickerFromCursor(ta.value, ta.selectionStart ?? ta.value.length);
  };

  const handleTextareaBlur = useCallback(() => {
    if (mentionPreviewOpenRef.current) return;
    setPickerOpen(false);
    setPickerQuery("");
    setAtStart(null);
    setActiveOptionId(null);
  }, []);

  const handleMentionPreviewOpenChange = useCallback((isOpen: boolean) => {
    if (isOpen) {
      mentionPreviewOpenRef.current = true;
      return;
    }
    taRef.current?.focus();
    queueMicrotask(() => {
      taRef.current?.focus();
      mentionPreviewOpenRef.current = false;
    });
  }, []);

  const handleKeyDown = useCallback((e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.nativeEvent.isComposing || composing.current) return;
    if (pickerOpen && e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      handleTextareaBlur();
      return;
    }
    if (e.key !== "Backspace") return;
    const ta = e.currentTarget;
    const start = ta.selectionStart ?? 0;
    const end = ta.selectionEnd ?? 0;
    if (start !== end) return;
    const text = ta.value;
    const scanFrom = Math.max(0, start - 64);
    const slice = text.slice(scanFrom, start);
    for (const m of slice.matchAll(MENTION_RE)) {
      const localIdx = m.index ?? 0;
      const absoluteStart = scanFrom + localIdx;
      const absoluteEnd = absoluteStart + m[0].length;
      if (absoluteEnd === start) {
        e.preventDefault();
        ta.setSelectionRange(absoluteStart, absoluteEnd);
        return;
      }
    }
  }, [handleTextareaBlur, pickerOpen]);

  // 受控文稿写回 DOM 后立即放好光标。等到下一帧会把作者紧接着输入的字移到光标后面。
  const insertionEnd = useRef<number | null>(null);
  useLayoutEffect(() => {
    const pos = insertionEnd.current;
    if (pos === null) return;
    insertionEnd.current = null;
    taRef.current?.focus();
    taRef.current?.setSelectionRange(pos, pos);
  }, [currentText, pickerOpen]);

  const handlePickerSelect = useCallback(
    (ref: { type: AssetKind; name: string }) => {
      const ta = taRef.current;
      const start = atStart;
      if (!ta || start === null) {
        setPickerOpen(false);
        return;
      }
      const before = currentText.slice(0, start);
      const cursor = ta.selectionStart ?? currentText.length;
      const after = currentText.slice(cursor);
      const insert = `@[${ref.name}] `;
      const next = before + insert + after;
      insertionEnd.current = before.length + insert.length;
      onChange(next);
      setPickerOpen(false);
      setPickerQuery("");
      setAtStart(null);
      setActiveOptionId(null);
    },
    [currentText, atStart, onChange],
  );

  const onScroll = () => {
    if (preRef.current && taRef.current) {
      preRef.current.scrollTop = taRef.current.scrollTop;
      preRef.current.scrollLeft = taRef.current.scrollLeft;
    }
  };

  return (
    <div className="flex flex-1 flex-col">
      <div className="mb-1 flex flex-wrap items-center justify-end gap-1 text-xs text-muted-foreground">
        {label && <span className="mr-auto text-sm font-medium text-foreground">{label}</span>}
        <div className="flex items-center gap-2">
          <PromptPreviewButton
            title={t("reference_prompt_preview_title")}
            beforeOpen={beforePreview}
            saveFirst={dirty}
            disabled={saving}
            load={(signal) => API.previewReferenceUnitPrompt(projectName, episode, unit.unit_id, currentText, { signal })}
            renderExtra={(result) =>
              result.text ? (
                <PromptPreviewReferences projectName={projectName} references={result.references} />
              ) : null
            }
          />
          {unit.duration_seconds !== undefined && <span className="tabular-nums">
            {unit.duration_seconds == null ? t("script_untimed") : t("reference_editor_unit_meta", { duration: unit.duration_seconds })}
          </span>}
        </div>
      </div>

      {unit.pending_authoring === true && (
        <div role="status" className="mb-2 shrink-0 rounded-lg border border-border/50 bg-warn/5 px-3 py-2 text-xs text-subtle-foreground">
          {t("reference_editor_pending_authoring_hint")}
        </div>
      )}

      <CurrentReferencesStrip items={currentReferences} projectName={projectName} />

      <div className="relative min-h-48 flex-1 rounded-md border border-input bg-background/60 transition-colors duration-fast focus-within:border-ring focus-within:ring-3 focus-within:ring-ring/50">
        <pre
          ref={preRef}
          aria-hidden
          data-overflow-ok="与输入框同步滚动的着色镜像层"
          className={`pointer-events-none absolute inset-0 m-0 overflow-hidden whitespace-pre-wrap break-words ${EDITOR_LAYER_CLASS}`}
        >
          {pickerOpen
            ? renderHighlightedTokens(tokens, atStart, setAnchorEl, voiceoverLabel)
            : staticHighlightedNodes}
          {currentText.endsWith("\n") ? "\u200b" : null}
        </pre>

        {/* eslint-disable-next-line no-restricted-syntax -- 与着色镜像层逐字对齐、同步滚动，Textarea 的自动撑高会破坏对齐 */}
        <textarea
          ref={taRef}
          value={currentText}
          onChange={handleChange}
          onCompositionStart={() => {
            composing.current = true;
            setPickerOpen(false);
          }}
          onCompositionEnd={(e) => {
            composing.current = false;
            handleCursorUpdate(e);
          }}
          onKeyUp={handleCursorUpdate}
          onKeyDown={handleKeyDown}
          onClick={handleCursorUpdate}
          onBlur={handleTextareaBlur}
          onScroll={onScroll}
          role="combobox"
          aria-expanded={pickerOpen}
          aria-controls={MENTION_PICKER_DEFAULT_ID}
          aria-autocomplete="list"
          aria-activedescendant={pickerOpen && activeOptionId ? activeOptionId : undefined}
          aria-describedby={unknownMentions.length > 0 ? "reference-editor-unknown-desc" : undefined}
          placeholder={t(label ? "shots_manuscript_hint" : "reference_editor_placeholder")}
          aria-label={label ?? t("reference_editor_aria_name")}
          spellCheck={false}
          className={`absolute inset-0 h-full w-full resize-none bg-transparent ${EDITOR_LAYER_CLASS} text-transparent caret-foreground placeholder:text-muted-foreground focus:outline-none`}
        />

        {pickerOpen && anchorEl && (
          <MentionPicker
            open
            query={pickerQuery}
            candidates={candidates}
            projectName={projectName}
            anchorElement={anchorEl}
            returnFocusRef={taRef}
            onPreviewOpenChange={handleMentionPreviewOpenChange}
            onSelect={handlePickerSelect}
            onClose={() => {
              setPickerOpen(false);
              setPickerQuery("");
              setAtStart(null);
              setActiveOptionId(null);
            }}
            onActiveChange={setActiveOptionId}
          />
        )}
      </div>

      {unit.source_text !== undefined && <SourceTextReadonly text={unit.source_text} className="mt-3 shrink-0" />}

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
