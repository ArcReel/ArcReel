import { useCallback, useEffect, useEffectEvent, useMemo, useRef, useState, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import { Mic } from "lucide-react";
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
  }));
  return { product, character, scene, prop };
}

type TabKey = "all" | AssetKind;

export interface MentionPickerProps {
  open: boolean;
  query: string;
  candidates: Partial<Record<AssetKind, MentionCandidate[]>>;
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

interface FlatItem {
  type: AssetKind;
  name: string;
  imagePath: string | null;
  globalIndex: number;
}

const GROUP_ORDER: AssetKind[] = ["product", "character", "scene", "prop"];
const TAB_ORDER: TabKey[] = ["all", "product", "character", "scene", "prop"];

interface MentionOptionRowProps {
  kind: AssetKind;
  item: MentionCandidate;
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
  const displayName = formatReferenceName(item.name);
  const previewItem =
    item.imagePath && projectName
      ? buildProjectThumbnailPreview({
          projectName,
          path: item.imagePath,
          fingerprint,
          title: displayName,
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
            "size-8 shrink-0 overflow-hidden rounded-sm border hover:ring-2 hover:ring-ring",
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
            "flex size-8 shrink-0 items-center justify-center rounded-sm border",
            palette.bgClass,
            palette.borderClass,
          )}
        >
          <span className={cn("size-2 rounded-full", palette.dotClass)} />
        </span>
      )}
      <span id={labelId} className="flex min-w-0 flex-1 items-center gap-2">
        <TruncatedText text={displayName} focusable={false} className="min-w-0" />
        {splitDerivativeReference(item.name)[1] && (
          <span className="shrink-0 rounded-sm bg-primary/15 px-1 py-0.5 text-xs font-medium text-primary">
            {t(kind === "scene" ? "reference_picker_scene_derivative_tag" : "reference_picker_derivative_tag")}
          </span>
        )}
      </span>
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

  const filteredByQuery = useMemo(() => {
    const q = normalizeAssetName(query.trim()).toLowerCase();
    const result: Record<AssetKind, MentionCandidate[]> = { product: [], character: [], scene: [], prop: [] };
    for (const kind of GROUP_ORDER) {
      const arr = candidates[kind] ?? [];
      result[kind] = q.length === 0 ? arr : arr.filter((c) => normalizeAssetName(c.name).toLowerCase().includes(q));
    }
    return result;
  }, [candidates, query]);

  const filtered = useMemo(() => {
    if (activeTab === "all") return filteredByQuery;
    return {
      product: activeTab === "product" ? filteredByQuery.product : [],
      character: activeTab === "character" ? filteredByQuery.character : [],
      scene: activeTab === "scene" ? filteredByQuery.scene : [],
      prop: activeTab === "prop" ? filteredByQuery.prop : [],
    } satisfies Record<AssetKind, MentionCandidate[]>;
  }, [filteredByQuery, activeTab]);

  const totalsByKind: Record<AssetKind, number> = useMemo(
    () => ({
      product: filteredByQuery.product.length,
      character: filteredByQuery.character.length,
      scene: filteredByQuery.scene.length,
      prop: filteredByQuery.prop.length,
    }),
    [filteredByQuery],
  );

  const flat: FlatItem[] = useMemo(() => {
    const out: FlatItem[] = [];
    let idx = 0;
    for (const kind of GROUP_ORDER) {
      for (const item of filtered[kind]) {
        out.push({ type: kind, name: item.name, imagePath: item.imagePath, globalIndex: idx });
        idx += 1;
      }
    }
    return out;
  }, [filtered]);

  const indexByKey = useMemo(() => {
    const m = new Map<string, number>();
    for (const f of flat) {
      m.set(`${f.type}:${f.name}`, f.globalIndex);
    }
    return m;
  }, [flat]);

  const clampedActive = Math.min(activeIndex, Math.max(0, flat.length - 1));

  const lastPointerXY = useRef<{ x: number; y: number }>({ x: -1, y: -1 });

  const handleKey = useEffectEvent((e: KeyboardEvent) => {
    if (previewOpenRef.current || e.isComposing || e.keyCode === 229 || !flat.length) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActiveIndex(Math.min(flat.length - 1, clampedActive + 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActiveIndex(Math.max(0, clampedActive - 1));
    } else if (e.key === "Enter" || (e.key === "Tab" && !e.shiftKey)) {
      e.preventDefault();
      const item = flat[clampedActive];
      if (item) onSelect({ type: item.type, name: item.name });
    }
  });

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => handleKey(e);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  useEffect(() => {
    const current = flat[clampedActive];
    if (current) document.getElementById(optionId(current.type, current.name))?.scrollIntoView?.({ block: "nearest" });
    if (!onActiveChange) return;
    onActiveChange(current ? optionId(current.type, current.name) : null);
  }, [flat, clampedActive, onActiveChange]);

  const empty = flat.length === 0;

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
        className="glass-surface w-80 overflow-hidden rounded-2xl"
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
              const count =
                tab === "all"
                  ? totalsByKind.product + totalsByKind.character + totalsByKind.scene + totalsByKind.prop
                  : totalsByKind[tab];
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
                  <span>{t(`reference_picker_tab_${tab}`)}</span>
                  <span className="tabular-nums opacity-75">{count}</span>
                </button>
              );
            })}
          </div>
          <div
            id={listboxId ?? MENTION_PICKER_DEFAULT_ID}
            role="listbox"
            aria-label={t("reference_picker_title")}
            className={`relative max-h-60 overflow-y-auto p-1.5 ${className ?? ""}`}
          >
            {empty && (
              <p className="px-3 py-4 text-center text-xs text-muted-foreground">{t("reference_picker_empty")}</p>
            )}
            {!empty &&
              GROUP_ORDER.map((kind) => {
                const items = filtered[kind];
                if (items.length === 0) return null;
                const palette = assetColor(kind);
                const showGroupHeader = activeTab === "all";
                const groupLabel = t(`reference_picker_group_${kind}`);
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
                    {items.map((item) => {
                      const globalIndex = indexByKey.get(`${kind}:${item.name}`) ?? -1;
                      return (
                        <MentionOptionRow
                          key={`${kind}:${item.name}`}
                          kind={kind}
                          item={item}
                          active={globalIndex === clampedActive}
                          projectName={projectName}
                          fingerprint={item.imagePath ? (fingerprints[item.imagePath] ?? null) : null}
                          onPointerMove={(x, y) => {
                            lastPointerXY.current = { x, y };
                            if (clampedActive !== globalIndex) setActiveIndex(globalIndex);
                          }}
                          onPointerEnter={(x, y) => {
                            const last = lastPointerXY.current;
                            if (last.x === x && last.y === y) return;
                            lastPointerXY.current = { x, y };
                            if (clampedActive !== globalIndex) setActiveIndex(globalIndex);
                          }}
                          onSelect={() => onSelect({ type: kind, name: item.name })}
                          onSelectSpeech={
                            kind === "character" && onSelectSpeech ? () => onSelectSpeech(item.name) : undefined
                          }
                        />
                      );
                    })}
                  </div>
                );
              })}
          </div>
        </ThumbnailPreviewGroup>
      </PopoverContent>
    </Popover>
  );
}
