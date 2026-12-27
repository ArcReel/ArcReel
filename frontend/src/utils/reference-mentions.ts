import type { Character, CharacterDerivative, ProjectData } from "@/types";
import type { AssetKind } from "@/types/generation/reference-video";

export const MENTION_RE = /(?<!\w)@(?:\[([^\]\r\n]+)\]|([\w\u4e00-\u9fff]+))/g;

const BOM_RE = /\uFEFF/gu;

const XML_ENTITIES: Record<string, string> = {
  lt: "<",
  gt: ">",
  quot: '"',
  apos: "'",
  amp: "&",
};

const XML_ENTITY_RE = /&(lt|gt|quot|apos|amp);/g;
const PLAIN_ENTITY_ESCAPE_RE = /&(?=(?:lt|gt|quot|apos|amp);)/g;
const PYTHON_SPACE_CHAR_SOURCE = String.raw`(?:(?!\ufeff)[\s\x1c-\x1f\x85])`;
const SAY_NAME_END_SOURCE = String.raw`(?=(?!\ufeff)[\s\x1c-\x1f\x85/>]|$)`;
const PLAIN_SAY_ESCAPE_RE = new RegExp(String.raw`<(?=\/?say${SAY_NAME_END_SOURCE})`, "giu");
const SAY_TAG_RE = new RegExp(
  String.raw`<say${PYTHON_SPACE_CHAR_SOURCE}+who${PYTHON_SPACE_CHAR_SOURCE}*=${PYTHON_SPACE_CHAR_SOURCE}*(?:"([^"]*)"|'([^']*)')${PYTHON_SPACE_CHAR_SOURCE}*>((?:(?!<\/?say${SAY_NAME_END_SOURCE})[^\r\n])*?)<\/say${PYTHON_SPACE_CHAR_SOURCE}*>`,
  "giu",
);
const SAY_TOKEN_CHECK_RE = new RegExp(String.raw`<\/?say${SAY_NAME_END_SOURCE}|＜\/?say`, "iu");

function normalizeSource(text: string): string {
  return text.replace(BOM_RE, "").normalize("NFC");
}

export function unescapeSpeechXml(value: string): string {
  if (!value.includes("&")) return value;
  return value.replace(XML_ENTITY_RE, (_, name: string) => XML_ENTITIES[name] ?? `&${name};`);
}

export function escapeSpeechAttr(value: string): string {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll('"', "&quot;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

export function escapeSpeechBody(value: string): string {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

export function escapePlainPromptText(value: string): string {
  return value
    .replace(PLAIN_ENTITY_ESCAPE_RE, "&amp;")
    .replace(PLAIN_SAY_ESCAPE_RE, "&lt;");
}

// eslint-disable-next-line no-control-regex -- 须对齐 Python str.splitlines() 的全部控制换行符
const SPEECH_LINE_BREAK_RE = /[\r\n\x0b\x0c\x1c-\x1e\x85\u2028\u2029]+/gu;

export function formatSayTag(who: string, text: string): string {
  const singleLine = text.replace(SPEECH_LINE_BREAK_RE, " ");
  return `<say who="${escapeSpeechAttr(who)}">${escapeSpeechBody(singleLine)}</say>`;
}

export function hasSayTag(text: string): boolean {
  return SAY_TOKEN_CHECK_RE.test(text);
}

export function mentionNameFromMatch(match: RegExpMatchArray): string {
  return normalizeSource(match[1] ?? match[2] ?? "");
}

// eslint-disable-next-line no-control-regex -- 须对齐 Python str.strip() 与 BOM 归一后的非空白判定
const NON_PYTHON_SPACE_RE = /[^\s\x1c-\x1f\x85\ufeff]/u;

export function hasSpokenText(text: string): boolean {
  return NON_PYTHON_SPACE_RE.test(text);
}

const DERIVATIVE_SEPARATOR = "/";

export function splitDerivativeReference(name: string): [string, string] {
  const at = name.indexOf(DERIVATIVE_SEPARATOR);
  return at < 0 ? [name, ""] : [name.slice(0, at), name.slice(at + 1)];
}

export type SpeechSyntax = "say" | "legacy";

export interface SpeechMark {
  speaker: string;
  text: string;
  raw: string;
  derivative: string;
  syntax: SpeechSyntax;
}

// eslint-disable-next-line no-control-regex -- 须显式匹配 U+001F，对齐 Python str.isspace()
const INLINE_SPACE_RE = /[\s\x1f]/u;

const SPEAKER_SEPARATORS = "：:";
const LEGACY_NARRATOR_LABELS = ["旁白", "画外音"] as const;
const LEGACY_NARRATOR_BOUNDARY = new Set([..."。！？；，、,.!?;"]);

function hasLegacyNarratorLabel(text: string, cursor: number, head: number): boolean {
  const segment = text.slice(cursor, head);
  for (const label of LEGACY_NARRATOR_LABELS) {
    if (!segment.endsWith(label)) continue;
    const pos = head - label.length;
    if (pos === cursor || INLINE_SPACE_RE.test(text[pos - 1]) || LEGACY_NARRATOR_BOUNDARY.has(text[pos - 1])) {
      return true;
    }
  }
  return false;
}

export type SpeechPart = string | SpeechMark;

export function isSpeechMark(part: SpeechPart): part is SpeechMark {
  return typeof part !== "string";
}

interface MentionSpan {
  start: number;
  end: number;
  name: string;
}

function findLegacyBraceMark(
  text: string,
  mentions: MentionSpan[],
  cursor: number,
  initialScan: number,
  limit: number,
): { start: number; end: number; mark: SpeechMark } | null {
  let scan = initialScan;
  for (;;) {
    const open = text.indexOf("{", scan);
    if (open < 0 || open >= limit) return null;
    const enclosing = mentions.find((m) => m.start < open && open < m.end);
    if (enclosing) {
      scan = enclosing.end;
      continue;
    }
    let close = text.indexOf("}", open + 1);
    while (close >= 0 && close < limit && mentions.some((m) => m.start < close && close < m.end)) {
      close = text.indexOf("}", close + 1);
    }
    if (close < 0 || close >= limit) return null;
    const inner = text.slice(open + 1, close);
    if (inner.includes("{")) {
      scan = open + 1;
      continue;
    }
    if (!hasSpokenText(inner)) {
      scan = close + 1;
      continue;
    }

    let head = open;
    while (head > cursor && INLINE_SPACE_RE.test(text[head - 1])) head -= 1;
    let separatorColon = false;
    if (head > cursor && SPEAKER_SEPARATORS.includes(text[head - 1])) {
      head -= 1;
      separatorColon = true;
      while (head > cursor && INLINE_SPACE_RE.test(text[head - 1])) head -= 1;
    }

    let speaker = "";
    let derivative = "";
    let start = open;
    const mention = mentions.find((m) => m.end === head && m.start >= cursor);
    if (mention) {
      [speaker, derivative] = splitDerivativeReference(mention.name);
      if (!speaker) {
        scan = close + 1;
        continue;
      }
      start = mention.start;
    } else if (separatorColon) {
      if (!hasLegacyNarratorLabel(text, cursor, head)) {
        scan = close + 1;
        continue;
      }
    } else if (head > cursor && text[head - 1] === "]") {
      scan = close + 1;
      continue;
    }

    return {
      start,
      end: close + 1,
      mark: {
        speaker,
        text: unescapeSpeechXml(inner),
        raw: text.slice(start, close + 1),
        derivative,
        syntax: "legacy",
      },
    };
  }
}

export function splitSpeechLine(rawLine: string): SpeechPart[] {
  const line = normalizeSource(rawLine);
  const mentions: MentionSpan[] = [...line.matchAll(MENTION_RE)].map((m) => ({
    start: m.index ?? 0,
    end: (m.index ?? 0) + m[0].length,
    name: normalizeAssetName(mentionNameFromMatch(m)),
  }));
  const parts: SpeechPart[] = [];
  let cursor = 0;
  let scan = 0;
  const n = line.length;

  while (scan < n) {
    SAY_TAG_RE.lastIndex = scan;
    let sayMatch = SAY_TAG_RE.exec(line);
    while (sayMatch) {
      const matchStart = sayMatch.index;
      const enclosingSay = mentions.find((m) => m.start < matchStart && matchStart < m.end);
      if (!enclosingSay) break;
      SAY_TAG_RE.lastIndex = enclosingSay.end;
      sayMatch = SAY_TAG_RE.exec(line);
    }
    const sayLimit = sayMatch ? sayMatch.index : n;
    const legacy = findLegacyBraceMark(line, mentions, cursor, scan, sayLimit);
    if (legacy) {
      if (legacy.start > cursor) parts.push(line.slice(cursor, legacy.start));
      parts.push(legacy.mark);
      cursor = legacy.end;
      scan = legacy.end;
      continue;
    }
    if (!sayMatch) break;
    const rawWho = unescapeSpeechXml(sayMatch[1] ?? sayMatch[2] ?? "");
    const [speaker, derivative] = splitDerivativeReference(normalizeAssetName(rawWho));
    const spoken = unescapeSpeechXml(sayMatch[3] ?? "");
    const start = sayMatch.index;
    const end = start + sayMatch[0].length;
    if (!speaker || !hasSpokenText(spoken)) {
      scan = end;
      continue;
    }
    if (start > cursor) parts.push(line.slice(cursor, start));
    parts.push({
      speaker,
      derivative,
      text: spoken,
      raw: line.slice(start, end),
      syntax: "say",
    });
    cursor = end;
    scan = end;
  }

  if (cursor < n) parts.push(line.slice(cursor));
  return parts;
}

export function speakerReferenceOf(mark: Pick<SpeechMark, "speaker" | "derivative">): string {
  return mark.derivative ? `${mark.speaker}${DERIVATIVE_SEPARATOR}${mark.derivative}` : mark.speaker;
}

export function lineSpeechMarks(line: string): SpeechMark[] {
  return splitSpeechLine(line).filter(isSpeechMark);
}

export function promptHasCharacterSpeech(text: string | null | undefined): boolean {
  if (!text) return false;
  for (const line of splitScriptLines(text)) {
    for (const mark of lineSpeechMarks(line)) {
      if (mark.speaker) return true;
    }
  }
  return false;
}

export function stripSpeechMarks(line: string): string {
  return splitSpeechLine(line)
    .filter((part): part is string => !isSpeechMark(part))
    .join("");
}

// eslint-disable-next-line no-control-regex -- 须显式匹配 U+001C–U+001E，对齐 Python str.splitlines()
export const LINE_BREAK_RE = /(\r\n|[\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029])/;

// eslint-disable-next-line no-control-regex -- 须显式匹配 U+001C–U+001E，对齐 Python str.splitlines()
export const PROMPT_LINE_SPLIT_RE = /\r\n|[\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029]/gu;

export function splitScriptLines(text: string): string[] {
  if (text.length === 0) return [];
  const lines = normalizeSource(text).split(LINE_BREAK_RE).filter((_, i) => i % 2 === 0);
  if (lines[lines.length - 1] === "") lines.pop();
  return lines;
}

export function extractMentions(text: string): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of splitScriptLines(text)) {
    for (const part of splitSpeechLine(raw)) {
      if (isSpeechMark(part)) continue;
      for (const m of part.matchAll(MENTION_RE)) {
        const name = normalizeAssetName(mentionNameFromMatch(m));
        if (!seen.has(name)) {
          seen.add(name);
          out.push(name);
        }
      }
    }
  }
  return out;
}

type ProjectBuckets = Pick<ProjectData, "characters" | "scenes" | "props" | "products">;
type ProjectAssetKind = AssetKind;
export type MentionLookup = Record<string, ProjectAssetKind>;

// eslint-disable-next-line no-control-regex -- 须显式匹配 Python str.strip() 空白集中的控制字符
const PYTHON_STRIP_RE = /^[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+|[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+$/gu;

export function normalizeAssetName(name: string): string {
  return name.replace(PYTHON_STRIP_RE, "").normalize("NFC");
}

export function buildMentionLookup(project: ProjectBuckets | null | undefined): MentionLookup {
  const lookup: MentionLookup = Object.create(null) as MentionLookup;
  const claim = (name: string, kind: ProjectAssetKind) => {
    const key = normalizeAssetName(name);
    if (!Object.hasOwn(lookup, key)) lookup[key] = kind;
  };
  for (const name of Object.keys(project?.products ?? {})) claim(name, "product");
  for (const form of characterReferenceForms(project?.characters)) claim(form.name, "character");
  for (const name of Object.keys(project?.scenes ?? {})) claim(name, "scene");
  for (const name of Object.keys(project?.props ?? {})) claim(name, "prop");
  return lookup;
}

export interface CharacterForm {
  name: string;
  ownerName: string;
  derivativeName: string;
  asset: Character | CharacterDerivative;
}

export function characterReferenceForms(
  characters: Record<string, Character> | null | undefined,
): CharacterForm[] {
  const forms: CharacterForm[] = [];
  for (const [name, character] of Object.entries(characters ?? {})) {
    forms.push({ name, ownerName: name, derivativeName: "", asset: character });
    for (const [derivativeName, derivative] of Object.entries(character?.derivatives ?? {})) {
      forms.push({
        name: `${name}${DERIVATIVE_SEPARATOR}${derivativeName}`,
        ownerName: name,
        derivativeName,
        asset: derivative,
      });
    }
  }
  return forms;
}

export function formatReferenceName(name: string): string {
  const [owner, derivative] = splitDerivativeReference(name);
  return derivative ? `${owner} / ${derivative}` : name;
}

function humanizePlainPiece(rawSlice: string, formatMentions: boolean): string {
  if (!rawSlice) return "";
  if (!formatMentions) return unescapeSpeechXml(rawSlice);
  const out: string[] = [];
  let cursor = 0;
  for (const match of rawSlice.matchAll(MENTION_RE)) {
    const start = match.index ?? 0;
    if (start > cursor) {
      out.push(unescapeSpeechXml(rawSlice.slice(cursor, start)));
    }
    const name = normalizeAssetName(mentionNameFromMatch(match));
    out.push(name ? `@${formatReferenceName(name)}` : unescapeSpeechXml(match[0]));
    cursor = start + match[0].length;
  }
  if (cursor < rawSlice.length) {
    out.push(unescapeSpeechXml(rawSlice.slice(cursor)));
  }
  return out.join("");
}

export function humanizePromptText(raw: string, options?: { formatMentions?: boolean }): string {
  if (!raw) return "";
  const formatMentions = options?.formatMentions ?? true;
  return raw
    .replace(BOM_RE, "")
    .normalize("NFC")
    .split(PROMPT_LINE_SPLIT_RE)
    .map((line) => {
      let built = "";
      for (const part of splitSpeechLine(line)) {
        if (!isSpeechMark(part)) {
          built += humanizePlainPiece(part, formatMentions);
          continue;
        }
        const piece = part.speaker
          ? `${formatReferenceName(speakerReferenceOf(part))}：“${part.text}”`
          : `“${part.text}”`;
        if (built && !/[\s，,。！？.!?：:；;—]/u.test(built.slice(-1))) {
          built += " ";
        }
        built += piece;
      }
      return built;
    })
    .join("\n");
}
