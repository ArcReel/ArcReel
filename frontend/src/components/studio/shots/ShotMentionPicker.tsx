import { useCallback, useEffect, useEffectEvent, useMemo, useRef, useState, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import { ChevronDown, Mic } from "lucide-react";
import { cn } from "cn";
import { assetColor } from "@/utils/asset-colors";
import { Popover, PopoverContent } from "@/components/ui/popover";
import {
  buildProjectThumbnailPreview,
  ThumbnailPreviewButton,
  ThumbnailPreviewGroup,
} from "@/components/shared/media/ThumbnailPreview";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { useProjectsStore } from "@/stores/projects-store";
import {
  characterReferenceForms,
  sceneReferenceForms,
  formatReferenceName,
  normalizeAssetName,
  splitDerivativeReference,
} from "@/utils/reference-mentions";
import type { ProjectData } from "@/types";
import type { AssetKind } from "@/types/generation/reference-video";

export const MENTION_PICKER_DEFAULT_ID = "reference-editor-picker";

export interface MentionCandidate {
  name: string;
  imagePath: string | null;
  originals?: string[];
  views?: import("@/types/assets/asset-sheet").AssetViews;
}

export function buildMentionCandidates(
  project: ProjectData | null | undefined,
): Record<AssetKind, MentionCandidate[]> {
  const product = Object.entries(project?.products ?? {}).map(([name, item]) => ({
    name,
    imagePath: item.product_sheet || item.reference_images?.[0] || null,
    originals: item.product_sheet ? undefined : item.reference_images,
  }));
  const scene = sceneReferenceForms(project?.scenes).map((form) => ({
    name: form.name,
    imagePath: form.asset.scene_sheet ?? null,
  }));
  const prop = Object.entries(project?.props ?? {}).map(([name, item]) => ({
    name,
    imagePath: item.prop_sheet || null,
  }));
  const character = characterReferenceForms(project?.characters).map((form) => ({
    name: form.name,
    imagePath: form.asset.character_sheet ?? null,
    views: form.asset.views,
  }));
  return { product, character, scene, prop };
}

type TabKey = "all" | AssetKind;

export interface MentionPickerProps {
  open: boolean;
  query: string;
  candidates: Partial<Record<AssetKind, MentionCandidate[]>>;
  slotIndexByName?: ReadonlyMap<string, number>;
  onSelect: (ref: { type: AssetKind; name: string }) => void;
  onSelectSpeech?: (name: string) => void;
  onClose: () => void;
  projectName?: string;
  className?: string;
  listboxId?: string;
  onActiveChange?: (optionId: string | null) => void;
  anchorElement?: HTMLElement | null;
  returnFocusRef?: RefObject<HTMLElement | null>;
  onPreviewOpenChange?: (open: boolean) => void;
}

function optionId(kind: AssetKind, name: string): string {
  const safe = encodeURIComponent(name);
  return `reference-option-${kind}-${safe}`;
}

interface MentionFamily {
  key: string;
  owner: string;
  parent?: MentionCandidate;
  children: MentionCandidate[];
}

function groupCandidates(kind: AssetKind, items: MentionCandidate[], query: string) {
  const families = new Map<string, MentionFamily>();
  for (const item of items) {
    if (query && !normalizeAssetName(item.name).toLowerCase().includes(query)) continue;
    const [owner, child] = splitDerivativeReference(item.name);
    let family = families.get(owner);
    if (!family) {
      family = { key: `${kind}:${owner}`, owner, children: [] };
      families.set(owner, family);
    }
    if (child) family.children.push(item);
    else family.parent = item;
  }
  return [...families.values()];
}

const THUMB_SIZE = {
  scene: "h-6 w-11",
  character: "h-8 w-6",
  product: "size-7",
  prop: "size-7",
};

const GROUP_ORDER: AssetKind[] = ["product", "character", "scene", "prop"];
const TAB_ORDER: TabKey[] = ["all", "product", "character", "scene", "prop"];

interface MentionOptionRowProps {
  kind: AssetKind;
  item: MentionCandidate;
  meta?: string;
  slotIndex?: number;
  active: boolean;
  projectName?: string;
  fingerprint: number | null;
  onPointerMove: (x: number, y: number) => void;
  onPointerEnter: (x: number, y: number) => void;
  onSelect: () => void;
  onSelectSpeech?: () => void;
}

function MentionOptionRow({
  kind,
  item,
  meta,
  slotIndex,
  active,
  projectName,
  fingerprint,
  onPointerMove,
  onPointerEnter,
  onSelect,
  onSelectSpeech,
}: MentionOptionRowProps) {
  const { t } = useTranslation("dashboard");
  const palette = assetColor(kind);
  const id = optionId(kind, item.name);
  const labelId = `${id}-label`;
  const [, child] = splitDerivativeReference(item.name);
  const previewItem =
    item.imagePath && projectName
      ? buildProjectThumbnailPreview({
          projectName,
          path: item.imagePath,
          fingerprint,
          title: formatReferenceName(item.name),
        })
      : null;

  return (
    <div
      id={id}
      role="option"
      aria-selected={active}
      aria-labelledby={labelId}
      tabIndex={-1}
      onMouseMove={(e) => onPointerMove(e.clientX, e.clientY)}
      onMouseEnter={(e) => onPointerEnter(e.clientX, e.clientY)}
      onMouseDown={(e) => e.preventDefault()}
      onClick={onSelect}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onSelect();
        }
      }}
      className={cn(
        "flex w-full cursor-pointer items-center gap-2 rounded-lg px-2 py-1.5 text-left text-sm transition-colors duration-fast",
        active ? "bg-primary/14 text-foreground" : "text-subtle-foreground hover:bg-muted/80",
      )}
    >
      {previewItem ? (
        <ThumbnailPreviewButton
          item={previewItem}
          tabIndex={-1}
          stopPropagation
          preventFocusOnMouseDown
          className={cn(
            THUMB_SIZE[kind],
            "shrink-0 overflow-hidden rounded-sm border hover:ring-2 hover:ring-ring",
            palette.borderClass,
          )}
        >
          <img
            src={previewItem.thumbSrc}
            alt=""
            aria-hidden="true"
            loading="lazy"
            decoding="async"
            className="size-full object-cover"
          />
        </ThumbnailPreviewButton>
      ) : (
        <span
          aria-hidden="true"
          className={cn(
            THUMB_SIZE[kind],
            "flex shrink-0 items-center justify-center rounded-sm border",
            palette.bgClass,
            palette.borderClass,
          )}
        >
          <span className={cn("size-2 rounded-full", palette.dotClass)} />
        </span>
      )}
      <span id={labelId} className="flex min-w-0 flex-1 items-center gap-2">
        <TruncatedText text={child || item.name} focusable={false} className="min-w-0" />{" "}
        {meta && <span className="max-w-1/2 truncate text-xs text-muted-foreground">{meta}</span>}
      </span>
      {slotIndex && <span className="num shrink-0 rounded bg-muted px-1.5 py-0.5 text-[11px] font-medium text-muted-foreground">
        {t("reference_editor_current_ref_index", { index: slotIndex })}
      </span>}
      {onSelectSpeech && (
        <button
          type="button"
          tabIndex={-1}
          data-testid={`picker-say-${item.name}`}
          onMouseDown={(e) => {
            e.preventDefault();
            e.stopPropagation();
          }}
          onClick={(e) => {
            e.preventDefault();
            e.stopPropagation();
            onSelectSpeech();
          }}
          className="inline-flex shrink-0 items-center gap-1 rounded-full border border-border/65 bg-background/85 px-2 py-0.5 text-[11.5px] font-medium text-muted-foreground transition-colors hover:border-amber-500/45 hover:bg-amber-500/12 hover:text-foreground"
        >
          <Mic aria-hidden className="size-3 opacity-75" />
          {t("rich_prompt_speak_action")}
        </button>
      )}
    </div>
  );
}

export function MentionPicker({
  open,
  query,
  candidates,
  slotIndexByName,
  onSelect,
  onSelectSpeech,
  onClose,
  projectName,
  className,
  listboxId,
  onActiveChange,
  anchorElement,
  returnFocusRef,
  onPreviewOpenChange,
}: MentionPickerProps) {
  const { t } = useTranslation("dashboard");
  const fingerprints = useProjectsStore((s) => s.assetFingerprints);
  const [popoverEl, setPopoverEl] = useState<HTMLDivElement | null>(null);
  const previewOpenRef = useRef(false);

  const handlePreviewOpenChange = useCallback(
    (nextOpen: boolean) => {
      if (nextOpen) {
        previewOpenRef.current = true;
        onPreviewOpenChange?.(true);
        return;
      }
      onPreviewOpenChange?.(false);
      queueMicrotask(() => {
        previewOpenRef.current = false;
      });
    },
    [onPreviewOpenChange],
  );
  const [activeIndex, setActiveIndex] = useState(0);
  const [activeTab, setActiveTab] = useState<TabKey>("all");
  const [syncedQuery, setSyncedQuery] = useState(query);
  const [syncedTab, setSyncedTab] = useState<TabKey>(activeTab);
  if (syncedQuery !== query || syncedTab !== activeTab) {
    setSyncedQuery(query);
    setSyncedTab(activeTab);
    setActiveIndex(0);
  }

  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const search = normalizeAssetName(query.trim()).toLowerCase();
  const groups = useMemo(() => GROUP_ORDER.map(kind => ({
    kind, families: groupCandidates(kind, candidates[kind] ?? [], search),
  })).filter(group => group.families.length), [candidates, search]);
  if (activeTab !== "all" && !groups.some(group => group.kind === activeTab)) setActiveTab("all");

  const { visible, keyboardOptions } = useMemo(() => {
    const keyboardOptions: { type: AssetKind; name: string }[] = [];
    const visible = groups.filter(({ kind }) => activeTab === "all" || activeTab === kind).map(({ kind, families }) => {
      const option = (item: MentionCandidate) => ({ item, index: keyboardOptions.push({ type: kind, name: item.name }) - 1 });
      return { kind, families: families.map(({ key, owner, parent, children }) => {
        const foldable = !search && children.length > 3;
        const folded = foldable && !expanded.has(key);
        return {
          key, owner, foldable, folded, count: children.length,
          parent: parent && option(parent),
          children: (folded ? children.slice(0, 2) : children).map(option),
        };
      }) };
    });
    return { visible, keyboardOptions };
  }, [groups, activeTab, search, expanded]);

  const clampedActive = Math.min(activeIndex, Math.max(0, keyboardOptions.length - 1));

  const lastPointerXY = useRef<{ x: number; y: number }>({ x: -1, y: -1 });

  const handleKey = useEffectEvent((e: KeyboardEvent) => {
    if (previewOpenRef.current || e.isComposing || e.keyCode === 229 || !keyboardOptions.length) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      e.stopPropagation();
      setActiveIndex(Math.min(keyboardOptions.length - 1, clampedActive + 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      e.stopPropagation();
      setActiveIndex(Math.max(0, clampedActive - 1));
    } else if (e.key === "Enter" || (e.key === "Tab" && !e.shiftKey)) {
      e.preventDefault();
      e.stopPropagation();
      const item = keyboardOptions[clampedActive];
      onSelect({ type: item.type, name: item.name });
    }
  });

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => handleKey(e);
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [open]);

  useEffect(() => {
    const current = keyboardOptions[clampedActive];
    if (current) document.getElementById(optionId(current.type, current.name))?.scrollIntoView?.({ block: "nearest" });
    if (!onActiveChange) return;
    onActiveChange(current ? optionId(current.type, current.name) : null);
  }, [keyboardOptions, clampedActive, onActiveChange]);

  const empty = keyboardOptions.length === 0;

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        if (!next && !previewOpenRef.current) onClose();
      }}
    >
      <PopoverContent
        ref={setPopoverEl}
        anchor={anchorElement ?? undefined}
        align="start"
        sideOffset={4}
        initialFocus={false}
        finalFocus={false}
        className="glass-surface w-96 max-w-[calc(100vw-2rem)] overflow-hidden rounded-2xl p-0"
      >
        <ThumbnailPreviewGroup
          side="right"
          align="start"
          sideOffset={8}
          anchor={popoverEl}
          finalFocus={returnFocusRef}
          onFullscreenOpenChange={handlePreviewOpenChange}
        >
          <div role="tablist" aria-label={t("reference_picker_title")} className="flex flex-wrap border-b border-border/60 px-2.5 pt-1">
            {TAB_ORDER.map((tab) => {
              const count = groups.reduce((sum, group) =>
                sum + (tab === "all" || group.kind === tab ? group.families.length : 0), 0);
              if (!count && tab !== "all") return null;
              const isActive = tab === activeTab;
              return (
                <button
                  key={tab}
                  type="button"
                  role="tab"
                  aria-selected={isActive}
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => setActiveTab(tab)}
                  className={`focus-ring flex items-center gap-1 border-b-2 px-2 py-1.5 text-xs transition-colors duration-fast ${
                    isActive
                      ? "border-primary font-medium text-foreground"
                      : "border-transparent text-muted-foreground hover:text-foreground"
                  }`}
                >
                  <span>{t(`reference_picker_tab_${tab}`)}</span>{" "}
                  <span className="tabular-nums opacity-75">{count}</span>
                </button>
              );
            })}
          </div>
          <div
            id={listboxId ?? MENTION_PICKER_DEFAULT_ID}
            role="listbox"
            aria-label={t("reference_picker_title")}
            className={`relative max-h-80 overflow-y-auto p-1.5 ${className ?? ""}`}
          >
            {empty && (
              <p className="px-3 py-4 text-center text-xs text-muted-foreground">{t("reference_picker_empty")}</p>
            )}
            {!empty &&
              visible.map(({ kind, families }) => {
                const palette = assetColor(kind);
                const showGroupHeader = activeTab === "all";
                const groupLabel = t(`reference_picker_group_${kind}`);
                const row = ({ item, index }: { item: MentionCandidate; index: number }, meta?: string) => (
                  <MentionOptionRow
                    key={`${kind}:${item.name}`}
                    kind={kind}
                    item={item}
                    meta={meta}
                    slotIndex={slotIndexByName?.get(normalizeAssetName(item.name))}
                    active={index === clampedActive}
                    projectName={projectName}
                    fingerprint={item.imagePath ? (fingerprints[item.imagePath] ?? null) : null}
                    onPointerMove={(x, y) => {
                      lastPointerXY.current = { x, y };
                      if (clampedActive !== index) setActiveIndex(index);
                    }}
                    onPointerEnter={(x, y) => {
                      const last = lastPointerXY.current;
                      if (last.x === x && last.y === y) return;
                      lastPointerXY.current = { x, y };
                      if (clampedActive !== index) setActiveIndex(index);
                    }}
                    onSelect={() => onSelect({ type: kind, name: item.name })}
                    onSelectSpeech={
                      kind === "character" && onSelectSpeech ? () => onSelectSpeech(item.name) : undefined
                    }
                  />
                );
                return (
                  <div key={kind} role="group" aria-label={groupLabel}>
                    {showGroupHeader && (
                      <div
                        aria-hidden="true"
                        data-testid={`picker-group-${kind}`}
                        className={`px-2 py-1 text-xs font-medium ${palette.textClass}`}
                      >
                        {groupLabel}
                      </div>
                    )}
                    {families.map(({ key, owner, parent, children, count, foldable, folded }) => (
                      <div key={key}>
                        {parent && row(parent, count
                          ? t(kind === "scene" ? "assets:scene_derivatives_count" : "assets:derivatives_count", { count })
                          : undefined)}
                        {count > 0 && <div className={parent ? "ml-4 border-l border-border/70 pl-2.5" : undefined}>
                          {children.map(child => row(child, parent ? undefined : `· ${owner}`))}
                          {foldable && <button type="button" aria-expanded={!folded}
                            className="focus-ring flex items-center gap-1 rounded-md px-2 py-1 text-xs text-muted-foreground hover:text-primary"
                            onMouseDown={event => event.preventDefault()}
                            onClick={() => {
                              setActiveIndex(parent?.index ?? children[0].index);
                              setExpanded(previous => {
                                const next = new Set(previous);
                                if (folded) next.add(key);
                                else next.delete(key);
                                return next;
                              });
                            }}>
                            {folded ? t("reference_picker_show_more", { count: count - 2 }) : t("source_collapse")}
                            <ChevronDown aria-hidden className={cn("size-3", !folded && "rotate-180")} />
                          </button>}
                        </div>}
                      </div>
                    ))}
                  </div>
                );
              })}
          </div>
        </ThumbnailPreviewGroup>
      </PopoverContent>
    </Popover>
  );
}
