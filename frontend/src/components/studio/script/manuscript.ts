import type { AssetSheetType } from "@/types";
import {
  extractMentions,
  lineSpeechMarks,
  normalizeAssetName,
  splitDerivativeReference,
  splitScriptLines,
  type MentionLookup,
} from "@/utils/reference-mentions";
import { identity, shotAssetFields, type Kind, type Shot } from "./content";

export interface Paragraph {
  offset: number;
  text: string;
  shots: string[];
}

// DOM ranges use UTF-16 offsets. Persisted spans count Unicode code points like episode cuts.
export function linkParagraphs(text: string, items: Shot[], kind: Kind): Paragraph[] {
  const paragraphs = Array.from(text.matchAll(/[^\r\n]+/g), match => ({
    text: match[0], offset: match.index, shots: [] as string[],
  })).filter(p => p.text.trim());
  const offsets = [0];
  if (items.some(item => item.source_anchor)) {
    for (const char of text) offsets.push(offsets[offsets.length - 1] + char.length);
  }
  for (const item of items) {
    let start: number, end: number;
    if (item.source_anchor) {
      start = offsets[item.source_anchor.start];
      end = offsets[item.source_anchor.end];
      if (!(start < end)) continue;
    } else {
      const excerpt = (kind === "segments" ? item.novel_text : item.source_text)?.trim();
      if (!excerpt) continue;
      start = text.indexOf(excerpt);
      if (start < 0 || text.indexOf(excerpt, start + 1) !== -1) continue;
      end = start + excerpt.length;
    }
    for (const p of paragraphs) {
      if (p.offset >= end) break;
      if (p.offset + p.text.length > start) p.shots.push(identity(item, kind));
    }
  }
  return paragraphs;
}

export function references(shot: Shot, kind: Kind, lookup: MentionLookup) {
  const refs = new Map<string, { type: AssetSheetType; name: string }>();
  function add(type: AssetSheetType, name: string) {
    if (name.trim()) refs.set(type + "/" + name, { type, name });
  }
  const hasBaseCharacter = (speaker: string) => {
    const target = normalizeAssetName(speaker);
    for (const item of refs.values()) {
      if (item.type === "character" && normalizeAssetName(splitDerivativeReference(item.name)[0]) === target) {
        return true;
      }
    }
    return false;
  };
  const addSpeaker = (speaker: string) => {
    if (speaker && !hasBaseCharacter(speaker)) add("character", speaker);
  };
  for (const { key } of shotAssetFields(kind)) {
    const type = key === "scenes" ? "scene" : key === "props" ? "prop" : key === "products_in_shot" ? "product" : "character";
    for (const name of (shot[key] as string[] | undefined) ?? []) add(type, name);
  }
  if (kind === "video_units") {
    for (const name of extractMentions(shot.text ?? "")) if (lookup[name]) add(lookup[name], name);
    for (const line of splitScriptLines(shot.text ?? "")) {
      for (const mark of lineSpeechMarks(line)) addSpeaker(mark.speaker);
    }
  } else if (shot.video_prompt) {
    for (const line of splitScriptLines(shot.video_prompt)) {
      for (const mark of lineSpeechMarks(line)) addSpeaker(mark.speaker);
    }
  }
  return [...refs.values()];
}
