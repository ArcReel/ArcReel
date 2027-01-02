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

// Match storyboard_image_input. Only actual, distinct images advance the model's numbering.
export function deriveStoryboardReferenceSlots({ kind, value, project, sources, linkedImage, materials = [], extra = [] }: Inputs) {
  const slots: Slot[] = [];
  const paths = new Set<string>();
  const bound = new Set<string>();
  const slotIndexByName = new Map<string, number>();
  const lookup = Object.create(null) as MentionLookup;
  const candidates: Partial<Record<AssetKind, MentionCandidate[]>> = {};
  const all = buildMentionCandidates(project);
  const groups = shotAssetFields(kind).sort((a, b) => Number(b.type === "product") - Number(a.type === "product"));
  const products = new Map(Object.entries(project?.products ?? {}).map(([name, item]) => [normalizeAssetName(name), item]));
  const append = (slot: Slot) => {
    if (slot.imagePath) {
      const path = slot.imagePath.normalize("NFC").replaceAll("\\", "/").replace(/(^|\/)\.\//g, "$1");
      if (paths.has(path)) return;
      paths.add(path);
      slot.slotIndex = paths.size;
      const name = normalizeAssetName(slot.name);
      if (slot.kind !== "material" && slot.kind !== "continuity" && !slotIndexByName.has(name)) {
        slotIndexByName.set(name, slot.slotIndex);
      }
    }
    slots.push(slot);
  };
  for (const { type, key } of groups) {
    const options = all[type];
    candidates[type] = options;
    const assets = new Map(options.map(item => [normalizeAssetName(item.name), item]));
    for (const name of assets.keys()) lookup[name] ??= type;
    const field = value[key] ?? (type === "scene" ? value.scene_in_shot : undefined);
    const names: string[] = typeof field === "string" ? [field] : (field as string[] | undefined) ?? [];
    for (const raw of new Set(names.map(normalizeAssetName))) {
      bound.add(raw);
      const asset = assets.get(raw);
      if (!asset) {
        append({ kind: type, name: raw, imagePath: null, status: "unknown" });
        continue;
      }
      const name = asset.name;
      if (type === "product") {
        const item = products.get(raw);
        const images = [item?.product_sheet, ...(item?.reference_images ?? [])].filter((image): image is string => !!image);
        if (!images.length) append({ kind: type, name, imagePath: null, status: "text" });
        for (const imagePath of images) append({ kind: type, name, imagePath });
        continue;
      }
      const source = type === "character" ? sources?.get(raw) ?? { imagePath: asset.imagePath, views: asset.views } : undefined;
      const images = source ? selectedViews(raw, source, value.reference_views) : [{ path: asset.imagePath }];
      images.forEach(({ path }, index) => append({ kind: type, name, imagePath: path,
        source: index === 0 ? source : undefined, status: path ? undefined : "missing" }));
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
  return { slots, slotIndexByName, unboundMentions, unknownMentions, candidates, lookup };
}
