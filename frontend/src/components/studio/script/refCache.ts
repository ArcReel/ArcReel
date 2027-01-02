import type { MentionLookup } from "@/utils/reference-mentions";
import type { Kind, Shot } from "./content";
import { references } from "./manuscript";

type RefList = ReturnType<typeof references>;

const cacheByLookup = new WeakMap<MentionLookup, WeakMap<Shot, Map<Kind, RefList>>>();

export function cachedReferences(shot: Shot, kind: Kind, lookup: MentionLookup): RefList {
  let byShot = cacheByLookup.get(lookup);
  if (!byShot) {
    byShot = new WeakMap();
    cacheByLookup.set(lookup, byShot);
  }
  let byKind = byShot.get(shot);
  if (!byKind) {
    byKind = new Map();
    byShot.set(shot, byKind);
  }
  const hit = byKind.get(kind);
  if (hit) return hit;
  const refs = references(shot, kind, lookup);
  byKind.set(kind, refs);
  return refs;
}
