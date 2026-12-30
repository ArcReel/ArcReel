import type { Character, CharacterDerivative, ProjectData, Scene, SceneDerivative } from "@/types";
import type { AssetKind } from "@/types/generation/reference-video";

export const MENTION_RE = /(?<!\w)@(?:\[([^\]\n]+)\]|([\w\u4e00-\u9fff]+))/g;

const EXOTIC_LINE_BREAK_RE = /\r\n|[\r\u0085\u2028\u2029]/gu;

function isIgnorableControlCode(code: number): boolean {
  if (code === 0xfeff || code === 0x7f) return true;
  return code <= 0x1f && code !== 0x09 && code !== 0x0a && code !== 0x0d;
}

function stripIgnorableControlBytes(text: string): string {
  let out = "";
  let chunkStart = 0;
  for (let i = 0; i < text.length; i += 1) {
    if (isIgnorableControlCode(text.charCodeAt(i))) {
      out += text.slice(chunkStart, i);
      chunkStart = i + 1;
    }
  }
  return chunkStart === 0 ? text : out + text.slice(chunkStart);
}

const XML_ENTITIES: Record<string, string> = {
  lt: "<",
  gt: ">",
  quot: '"',
  apos: "'",
  amp: "&",
};

const XML_ENTITY_RE = /&(lt|gt|quot|apos|amp);/g;
const PLAIN_ENTITY_ESCAPE_RE = /&(?=(?:lt|gt|quot|apos|amp);)/g;
const PLAIN_SAY_ESCAPE_RE = /<(?=\/?say(?=[\s/>]|$))/giu;
const SAY_TAG_RE = /<say\s+who\s*=\s*(?:"([^"]*)"|'([^']*)')\s*>((?:(?!<\/?say(?=[\s/>]|$))[^\n])*?)<\/say\s*>/giu;
const SAY_TOKEN_CHECK_RE = /<\/?say(?=[\s/>]|$)|＜\/?say/iu;

export function normalizePromptSource(text: string): string {
  return stripIgnorableControlBytes(text).replace(EXOTIC_LINE_BREAK_RE, "\n").normalize("NFC");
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

export function normalizeSpeakerName(who: string): string {
  const cleaned = normalizePromptSource(who).replaceAll("\n", " ").trim();
  return splitDerivativeReference(cleaned)[0].trim();
}

export function formatSayTag(who: string, text: string): string {
  const cleanWho = normalizeSpeakerName(who);
  const singleLine = normalizePromptSource(text).replace(/\n+/g, " ").trim();
  return `<say who="${escapeSpeechAttr(cleanWho)}">${escapeSpeechBody(singleLine)}</say>`;
}

export function hasSayTag(text: string): boolean {
  return SAY_TOKEN_CHECK_RE.test(normalizePromptSource(text));
}

export function mentionNameFromMatch(match: RegExpMatchArray): string {
  return normalizePromptSource(match[1] ?? match[2] ?? "");
}

export function hasSpokenText(text: string): boolean {
  return Boolean(normalizePromptSource(text).trim());
}

const DERIVATIVE_SEPARATOR = "/";

export function splitDerivativeReference(name: string): [string, string] {
  const at = name.indexOf(DERIVATIVE_SEPARATOR);
  return at < 0 ? [name, ""] : [name.slice(0, at), name.slice(at + 1)];
}

export interface SpeechMark {
  speaker: string;
  text: string;
  raw: string;
}

export type SpeechPart = string | SpeechMark;

export function isSpeechMark(part: SpeechPart): part is SpeechMark {
  return typeof part !== "string";
}

export function normalizeAssetName(name: string): string {
  return normalizePromptSource(name).trim();
}

export function splitSpeechLine(rawLine: string): SpeechPart[] {
  const line = normalizePromptSource(rawLine);
  const mentions = [...line.matchAll(MENTION_RE)].map((m) => ({
    start: m.index ?? 0,
    end: (m.index ?? 0) + m[0].length,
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
      const enclosing = mentions.find((m) => m.start < matchStart && matchStart < m.end);
      if (!enclosing) break;
      SAY_TAG_RE.lastIndex = enclosing.end;
      sayMatch = SAY_TAG_RE.exec(line);
    }
    if (!sayMatch) break;
    const rawWho = unescapeSpeechXml(sayMatch[1] ?? sayMatch[2] ?? "");
    const speaker = normalizeSpeakerName(rawWho);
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
      text: spoken,
      raw: line.slice(start, end),
    });
    cursor = end;
    scan = end;
  }

  if (cursor < n) parts.push(line.slice(cursor));
  return parts;
}

export function lineSpeechMarks(line: string): SpeechMark[] {
  return splitSpeechLine(line).filter(isSpeechMark);
}

export function promptHasCharacterSpeech(text: string | null | undefined): boolean {
  if (!text) return false;
  return splitScriptLines(text).some((line) => lineSpeechMarks(line).length > 0);
}

export function stripSpeechMarks(line: string): string {
  return splitSpeechLine(line)
    .filter((part): part is string => !isSpeechMark(part))
    .join("");
}

export function splitScriptLines(text: string): string[] {
  if (!text) return [];
  const normalized = normalizePromptSource(text);
  if (!normalized) return [];
  const lines = normalized.split("\n");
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
        if (name && !seen.has(name)) {
          seen.add(name);
          out.push(name);
        }
      }
    }
  }
  return out;
}

type ProjectBuckets = Pick<ProjectData, "characters" | "scenes" | "props" | "products">;
export type MentionLookup = Record<string, AssetKind>;

export function buildMentionLookup(project: ProjectBuckets | null | undefined): MentionLookup {
  const lookup: MentionLookup = Object.create(null) as MentionLookup;
  const claim = (name: string, kind: AssetKind) => {
    const key = normalizeAssetName(name);
    if (!Object.hasOwn(lookup, key)) lookup[key] = kind;
  };
  for (const name of Object.keys(project?.products ?? {})) claim(name, "product");
  for (const form of characterReferenceForms(project?.characters)) claim(form.name, "character");
  for (const form of sceneReferenceForms(project?.scenes)) claim(form.name, "scene");
  for (const name of Object.keys(project?.props ?? {})) claim(name, "prop");
  return lookup;
}

interface ReferenceForm<T> {
  name: string;
  ownerName: string;
  derivativeName: string;
  asset: T;
}

function referenceForms<D, T extends { derivatives?: Record<string, D> }>(
  assets: Record<string, T> | null | undefined,
): ReferenceForm<T | D>[] {
  const forms: ReferenceForm<T | D>[] = [];
  for (const [name, asset] of Object.entries(assets ?? {})) {
    forms.push({ name, ownerName: name, derivativeName: "", asset });
    for (const [derivativeName, derivative] of Object.entries<D>(asset?.derivatives ?? {})) {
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

export const characterReferenceForms = referenceForms<CharacterDerivative, Character>;
export const sceneReferenceForms = referenceForms<SceneDerivative, Scene>;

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
  const normalized = normalizePromptSource(raw);
  if (!normalized) return "";
  return normalized
    .split("\n")
    .map((line) => {
      let built = "";
      for (const part of splitSpeechLine(line)) {
        if (!isSpeechMark(part)) {
          built += humanizePlainPiece(part, formatMentions);
          continue;
        }
        const piece = `${part.speaker}：“${part.text}”`;
        if (built && !/[\s，,。！？.!?：:；;—]/u.test(built.slice(-1))) {
          built += " ";
        }
        built += piece;
      }
      return built;
    })
    .join("\n");
}
