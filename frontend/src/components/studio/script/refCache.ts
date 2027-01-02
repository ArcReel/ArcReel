import type { MentionLookup } from "@/utils/reference-mentions";
import type { Kind, Shot } from "./content";
import { references } from "./manuscript";

type RefList = ReturnType<typeof references>;

interface CacheEntry {
  kind: Kind;
  lookup: MentionLookup;
  refs: RefList;
}

const cache = new WeakMap<Shot, CacheEntry>();

export function cachedReferences(shot: Shot, kind: Kind, lookup: MentionLookup): RefList {
  const hit = cache.get(shot);
  if (hit && hit.kind === kind && hit.lookup === lookup) return hit.refs;
  const refs = references(shot, kind, lookup);
  cache.set(shot, { kind, lookup, refs });
  return refs;
}
