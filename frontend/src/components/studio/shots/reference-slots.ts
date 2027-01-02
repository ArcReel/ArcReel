import type { ProjectData } from "@/types";
import type { AssetKind } from "@/types/generation/reference-video";
import type { MaterialRecord } from "@/types/materials";
import { extractMentions, MENTION_RE, normalizeAssetName, type MentionLookup } from "@/utils/reference-mentions";
import { shotAssetFields, type Kind, type Shot } from "../script/content";
import { buildMentionCandidates, type MentionCandidate } from "./ShotMentionPicker";
import { selectedViews, setViews, type ViewSource } from "./shot-views";

type Material = Pick<MaterialRecord, "id" | "name" | "relative_path">;
type Selection = { type: AssetKind; name: string };
type Slot = {
  name: string;
  imagePath: string | null;
  slotIndex?: number;
  status?: "unknown" | "missing" | "text";
} & (
  | { kind: AssetKind; source?: ViewSource }
  | { kind: "continuity" }
  | { kind: "material"; id: string; temporary: boolean }
);

type Inputs = {
  kind: Kind;
  value: Shot;
  project: ProjectData | null;
  sources?: ReadonlyMap<string, ViewSource>;
  linkedImage?: string | null;
  materials?: readonly Material[];
  extra?: readonly Material[];
};

export function changeShotAsset(kind: Kind, value: Shot, { type, name }: Selection, add: boolean): Shot {
  const field = shotAssetFields(kind).find(field => field.type === type);
  if (!field) return {};
  const names = (value[field.key] as string[] | undefined) ?? [];
  const key = normalizeAssetName(name);
  const kept = names.filter(n => normalizeAssetName(n) !== key);
  if (add) return kept.length === names.length ? { [field.key]: [...names, name] } : {};
  return {
    [field.key]: kept,
    ...(type === "character" && value.reference_views && { reference_views: setViews(value.reference_views, name, ["front"]) }),
  };
}

export function mentionToText(text: string, name: string) {
  return text.replace(MENTION_RE, (raw, wrapped: string | undefined, bare: string) => {
    const inner = wrapped ?? bare;
    return normalizeAssetName(inner) === normalizeAssetName(name) ? inner : raw;
  });
}

export function removeMentionTokens(text: string, name: string): string {
  const target = normalizeAssetName(name);
  if (!target || !text) return text;
  let changed = false;
  const lines = text.split("\n").map((line) => {
    let lineChanged = false;
    const stripped = line.replace(MENTION_RE, (raw, wrapped: string | undefined, bare: string) => {
      if (normalizeAssetName(wrapped ?? bare) !== target) return raw;
      lineChanged = true;
      changed = true;
      return "";
    });
    if (!lineChanged) return line;
    return stripped
      .replace(/[ \t]{2,}/g, " ")
      .replace(/([，。！？、；：（）【】《》])[ \t]+/g, "$1")
      .replace(/[ \t]+([，。！？、；：])/g, "$1")
      .trim();
  });
  return changed ? lines.join("\n").trim() : text;
}

export function removeShotAssetAndMentions(kind: Kind, value: Shot, selection: Selection): Shot {
  const next = changeShotAsset(kind, value, selection, false);
  const currentPrompt = value.image_prompt ?? "";
  const updatedPrompt = removeMentionTokens(currentPrompt, selection.name);
  if (updatedPrompt === currentPrompt) return next;
  return { ...next, image_prompt: updatedPrompt || null };
}

export function syncShotAssetsFromPrompt(
  kind: Kind,
  value: Shot,
  nextText: string,
  prevMentions: readonly string[],
  nextMentions: readonly string[],
  assetsByKey: ReadonlyMap<string, Selection>,
): Shot {
  const prev = new Set(prevMentions.map(normalizeAssetName).filter(Boolean));
  const next = new Set(nextMentions.map(normalizeAssetName).filter(Boolean));
  let current: Shot = { ...value, image_prompt: nextText || null };
  const patch: Shot = { image_prompt: nextText || null };
  for (const key of next) {
    if (prev.has(key)) continue;
    const asset = assetsByKey.get(key);
    if (!asset) continue;
    const change = changeShotAsset(kind, current, asset, true);
    Object.assign(patch, change);
    current = { ...current, ...change };
  }
  for (const key of prev) {
    if (next.has(key)) continue;
    const asset = assetsByKey.get(key);
    if (!asset) continue;
    const change = changeShotAsset(kind, current, asset, false);
    Object.assign(patch, change);
    current = { ...current, ...change };
  }
  return patch;
}

// Match storyboard_image_input. Only actual, distinct images advance the model's numbering.
export function deriveStoryboardReferenceSlots({ kind, value, project, sources, linkedImage, materials = [], extra = [] }: Inputs) {
  const slots: Slot[] = [];
  const paths = new Set<string>();
  const bound = new Set<string>();
  const slotIndexByName = new Map<string, number>();
  const assetsByKey = new Map<string, Selection>();
  const lookup = Object.create(null) as MentionLookup;
  const candidates: Partial<Record<AssetKind, MentionCandidate[]>> = {};
  const all = buildMentionCandidates(project);
  const groups = shotAssetFields(kind).sort((a, b) => Number(b.type === "product") - Number(a.type === "product"));
  const products = new Map(Object.entries(project?.products ?? {}).map(([name, item]) => [normalizeAssetName(name), item]));
  const normalizePath = (imagePath: string) =>
    imagePath.normalize("NFC").replaceAll("\\", "/").replace(/(^|\/)\.\//g, "$1");
  const append = (slot: Slot, keepDuplicate = true) => {
    if (slot.imagePath) {
      const path = normalizePath(slot.imagePath);
      if (paths.has(path)) {
        if (!keepDuplicate) return false;
      } else {
        paths.add(path);
        slot.slotIndex = paths.size;
        const name = normalizeAssetName(slot.name);
        if (slot.kind !== "material" && slot.kind !== "continuity" && !slotIndexByName.has(name)) {
          slotIndexByName.set(name, slot.slotIndex);
        }
      }
    }
    slots.push(slot);
    return true;
  };
  for (const { type, key } of groups) {
    const options = all[type];
    candidates[type] = options;
    const assets = new Map(options.map(item => [normalizeAssetName(item.name), item]));
    for (const [key, item] of assets) {
      lookup[key] ??= type;
      if (!assetsByKey.has(key)) assetsByKey.set(key, { type, name: item.name });
    }
    const field = value[key];
    const names: string[] = typeof field === "string" ? [field] : (field as string[] | undefined) ?? [];
    for (const raw of new Set(names.map(normalizeAssetName).filter(Boolean))) {
      bound.add(raw);
      const asset = assets.get(raw);
      if (!asset) {
        append({ kind: type, name: raw, imagePath: null, status: "unknown" });
        continue;
      }
      const name = asset.name;
      if (type === "product") {
        const item = products.get(raw);
        const seen = new Set<string>();
        const images = [item?.product_sheet, ...(item?.reference_images ?? [])].filter((image): image is string => {
          if (!image) return false;
          const normalized = normalizePath(image);
          if (seen.has(normalized)) return false;
          seen.add(normalized);
          return true;
        });
        if (!images.length) {
          append({ kind: type, name, imagePath: null, status: "text" });
          continue;
        }
        let added = 0;
        for (const imagePath of images) {
          if (append({ kind: type, name, imagePath }, false)) added += 1;
        }
        if (!added) append({ kind: type, name, imagePath: images[0] }, true);
        continue;
      }
      const source = type === "character" ? sources?.get(raw) ?? { imagePath: asset.imagePath, views: asset.views } : undefined;
      const images = source ? selectedViews(raw, source, value.reference_views) : [{ path: asset.imagePath }];
      let added = 0;
      images.forEach(({ path }, index) => {
        if (append({ kind: type, name, imagePath: path,
          source: index === 0 ? source : undefined, status: path ? undefined : "missing" }, false)) added += 1;
      });
      if (!added && images.length) {
        append({ kind: type, name, imagePath: images[0].path, source, status: images[0].path ? undefined : "missing" }, true);
      }
    }
  }

  const persisted = new Set((value.extra_reference_materials as string[] | undefined) ?? []);
  for (const id of persisted) {
    const item = materials.find(m => m.id === id) ?? extra.find(m => m.id === id);
    append({ kind: "material", id, name: item?.name ?? id, imagePath: item?.relative_path ?? null, temporary: false });
  }
  if (value.shot_reference) {
    append({ kind: "continuity", name: value.shot_reference.shot_id, imagePath: linkedImage ?? null });
  }
  for (const item of extra) {
    if (!persisted.has(item.id)) append({ kind: "material", id: item.id, name: item.name, imagePath: item.relative_path, temporary: true });
  }
  const unboundMentions = new Set<string>();
  const unknownMentions: string[] = [];
  for (const name of extractMentions(value.image_prompt ?? "")) {
    if (!lookup[name]) unknownMentions.push(name);
    else if (!bound.has(name)) unboundMentions.add(name);
  }
  return { slots, slotIndexByName, assetsByKey, unboundMentions, unknownMentions, candidates, lookup };
}
