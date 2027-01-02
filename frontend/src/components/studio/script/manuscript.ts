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
  if (!paragraphs.length || !items.length) return paragraphs;

  let offsets: Int32Array | null = null;
  let codePoints = 0;
  if (items.some(item => item.source_anchor)) {
    offsets = new Int32Array(text.length + 1);
    for (let i = 0; i < text.length; ) {
      offsets[codePoints++] = i;
      const code = text.charCodeAt(i);
      const isSurrogate = code >= 0xd800 && code <= 0xdbff && i + 1 < text.length
        && text.charCodeAt(i + 1) >= 0xdc00 && text.charCodeAt(i + 1) <= 0xdfff;
      i += isSurrogate ? 2 : 1;
    }
    offsets[codePoints] = text.length;
  }

  for (const item of items) {
    let start: number, end: number;
    if (item.source_anchor && offsets) {
      if (item.source_anchor.start < 0 || item.source_anchor.end > codePoints) continue;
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
    // Binary search for the first paragraph whose end (offset + text.length) > start.
    let lo = 0;
    let hi = paragraphs.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      const p = paragraphs[mid];
      if (p.offset + p.text.length <= start) lo = mid + 1;
      else hi = mid;
    }
    const shotId = identity(item, kind);
    for (let i = lo; i < paragraphs.length; i++) {
      const p = paragraphs[i];
      if (p.offset >= end) break;
      if (p.offset + p.text.length > start) p.shots.push(shotId);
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
  for (const { key, type } of shotAssetFields(kind)) {
    for (const name of (shot[key] as string[] | undefined) ?? []) add(type, name);
  }
  if (kind === "video_units") {
    for (const name of extractMentions(shot.text ?? "")) if (lookup[name]) add(lookup[name], name);
  }
  const prompt = kind === "video_units" ? shot.text : shot.video_prompt;
  for (const line of splitScriptLines(prompt ?? "")) {
    for (const mark of lineSpeechMarks(line)) addSpeaker(mark.speaker);
  }
  return [...refs.values()];
}
