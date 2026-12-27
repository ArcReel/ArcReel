import { Fragment, Node as PMNode, Schema, type Mark } from "prosemirror-model";
import {
  escapePlainPromptText,
  formatReferenceName,
  formatSayTag,
  hasSpokenText,
  isSpeechMark,
  MENTION_RE,
  mentionNameFromMatch,
  normalizeAssetName,
  PROMPT_LINE_SPLIT_RE,
  speakerReferenceOf,
  splitScriptLines,
  splitSpeechLine,
  unescapeSpeechXml,
} from "@/utils/reference-mentions";

export const promptRichTextSchema = new Schema({
  nodes: {
    doc: {
      content: "paragraph+",
    },
    paragraph: {
      content: "inline*",
      parseDOM: [{ tag: "p" }],
      toDOM() {
        return ["p", { class: "m-0 min-h-[1.5rem]" }, 0];
      },
    },
    text: {
      group: "inline",
    },
    mention: {
      inline: true,
      group: "inline",
      atom: true,
      selectable: true,
      marks: "",
      attrs: {
        name: { default: "" },
        raw: { default: "" },
      },
      parseDOM: [
        {
          tag: "span[data-mention]",
          getAttrs(dom) {
            const name = normalizeAssetName(dom.getAttribute("data-mention") ?? "");
            const raw = dom.getAttribute("data-raw") ?? "";
            return { name, raw };
          },
        },
      ],
      toDOM(node) {
        const name = String(node.attrs.name ?? "");
        const raw = String(node.attrs.raw ?? "");
        return [
          "span",
          {
            "data-mention": name,
            "data-raw": raw,
            "data-testid": `mention-pill-${name}`,
            contenteditable: "false",
            class:
              "ar-mention-pill mx-0.5 inline-flex cursor-pointer items-center rounded-md border px-1.5 py-0.5 align-baseline text-xs leading-5 font-medium select-none",
          },
          `@${formatReferenceName(name)}`,
        ];
      },
    },
  },
  marks: {
    say: {
      attrs: {
        who: { default: "" },
      },
      inclusive: false,
      excludes: "say",
      parseDOM: [
        {
          tag: "span[data-say-who]",
          getAttrs(dom) {
            return { who: normalizeAssetName(dom.getAttribute("data-say-who") ?? "") };
          },
        },
      ],
      toDOM(mark) {
        const who = String(mark.attrs.who ?? "");
        return [
          "span",
          {
            "data-say-who": who,
            title: who,
            class:
              "ar-say-span rounded-md bg-asset-character/12 px-1 py-0.5 text-foreground underline decoration-asset-character/55 decoration-2 underline-offset-4",
          },
          0,
        ];
      },
    },
  },
});

export interface ParsePromptOptions {
  parseMentions?: boolean;
}

export function formatMentionToken(name: string, preservedRaw?: string): string {
  const normalized = normalizeAssetName(name);
  if (!normalized) return "";
  if (preservedRaw) {
    const matches = [...preservedRaw.matchAll(MENTION_RE)];
    if (
      matches.length === 1 &&
      matches[0][0] === preservedRaw &&
      normalizeAssetName(mentionNameFromMatch(matches[0])) === normalized
    ) {
      return preservedRaw;
    }
  }
  return `@[${normalized}]`;
}

export function createMentionNode(name: string, raw?: string): PMNode {
  const normalized = normalizeAssetName(name);
  return promptRichTextSchema.nodes.mention.create({
    name: normalized,
    raw: formatMentionToken(normalized, raw),
  });
}

export function createSayMark(who: string): Mark {
  const normalized = normalizeAssetName(who).replace(/[\r\n]+/g, " ");
  return promptRichTextSchema.marks.say.create({ who: normalized });
}

function appendPlainNodes(out: PMNode[], rawSlice: string, parseMentions: boolean): void {
  if (!rawSlice) return;
  if (!parseMentions) {
    const plain = unescapeSpeechXml(rawSlice);
    if (plain) out.push(promptRichTextSchema.text(plain));
    return;
  }
  let cursor = 0;
  for (const match of rawSlice.matchAll(MENTION_RE)) {
    const start = match.index ?? 0;
    if (start > cursor) {
      const before = unescapeSpeechXml(rawSlice.slice(cursor, start));
      if (before) out.push(promptRichTextSchema.text(before));
    }
    const name = normalizeAssetName(mentionNameFromMatch(match));
    if (name) {
      out.push(createMentionNode(name, match[0]));
    } else {
      const literal = unescapeSpeechXml(match[0]);
      if (literal) out.push(promptRichTextSchema.text(literal));
    }
    cursor = start + match[0].length;
  }
  if (cursor < rawSlice.length) {
    const tail = unescapeSpeechXml(rawSlice.slice(cursor));
    if (tail) out.push(promptRichTextSchema.text(tail));
  }
}

function parseLineToParagraph(line: string, parseMentions: boolean): PMNode {
  const children: PMNode[] = [];
  for (const part of splitSpeechLine(line)) {
    if (!isSpeechMark(part)) {
      appendPlainNodes(children, part, parseMentions);
      continue;
    }
    const who = speakerReferenceOf(part);
    if (!who) {
      const decoded = unescapeSpeechXml(part.raw);
      if (decoded) children.push(promptRichTextSchema.text(decoded));
      continue;
    }
    if (part.text) {
      children.push(promptRichTextSchema.text(part.text, [createSayMark(who)]));
    }
  }
  return promptRichTextSchema.nodes.paragraph.create(null, Fragment.fromArray(children));
}

export function parsePromptToDoc(rawPrompt: string, options?: ParsePromptOptions): PMNode {
  const parseMentions = options?.parseMentions ?? true;
  const normalized = rawPrompt.replace(/\uFEFF/gu, "").normalize("NFC");
  if (!normalized) {
    return promptRichTextSchema.nodes.doc.create(null, [promptRichTextSchema.nodes.paragraph.create()]);
  }
  const rawLines = normalized.split(PROMPT_LINE_SPLIT_RE);
  const paragraphs = rawLines.map((line) => parseLineToParagraph(line, parseMentions));
  return promptRichTextSchema.nodes.doc.create(null, Fragment.fromArray(paragraphs));
}

function serializeParagraph(paragraph: PMNode): string {
  const pieces: string[] = [];
  let pendingSayWho: string | null = null;
  let pendingSayText = "";

  const flushSay = () => {
    if (pendingSayWho === null) return;
    if (hasSpokenText(pendingSayText)) {
      pieces.push(formatSayTag(pendingSayWho, pendingSayText));
    } else if (pendingSayText) {
      pieces.push(escapePlainPromptText(pendingSayText));
    }
    pendingSayWho = null;
    pendingSayText = "";
  };

  paragraph.forEach((child) => {
    if (child.type === promptRichTextSchema.nodes.mention) {
      flushSay();
      const prev = pieces[pieces.length - 1] ?? "";
      if (prev && /[A-Za-z0-9._%+-]$/u.test(prev)) {
        pieces.push(" ");
      }
      pieces.push(formatMentionToken(String(child.attrs.name ?? ""), String(child.attrs.raw ?? "")));
      return;
    }
    if (!child.isText) {
      flushSay();
      return;
    }
    // eslint-disable-next-line no-control-regex -- 须对齐 Python str.splitlines() 的全部控制换行符
    const text = (child.text ?? "").replace(/[\r\n\x0b\x0c\x1c-\x1e\x85\u2028\u2029]+/gu, " ");
    if (!text) return;
    const sayMark = promptRichTextSchema.marks.say.isInSet(child.marks);
    const who = sayMark ? normalizeAssetName(String(sayMark.attrs.who ?? "")) : "";
    if (sayMark && who) {
      if (pendingSayWho === who) {
        pendingSayText += text;
      } else {
        flushSay();
        pendingSayWho = who;
        pendingSayText = text;
      }
      return;
    }
    flushSay();
    pieces.push(escapePlainPromptText(text));
  });

  flushSay();
  return pieces.join("");
}

export function serializeDocToPrompt(doc: PMNode): string {
  const lines: string[] = [];
  doc.forEach((node) => {
    if (node.type === promptRichTextSchema.nodes.paragraph) {
      lines.push(serializeParagraph(node));
    }
  });
  return lines.join("\n");
}

export interface SaySpanRange {
  from: number;
  to: number;
  who: string;
  text: string;
}

export function collectSaySpans(doc: PMNode): SaySpanRange[] {
  const spans: SaySpanRange[] = [];
  doc.descendants((node, pos) => {
    if (node.type !== promptRichTextSchema.nodes.paragraph) return true;
    let active: SaySpanRange | null = null;
    let offset = 0;
    for (let i = 0; i < node.childCount; i += 1) {
      const child = node.child(i);
      const childFrom = pos + 1 + offset;
      const childTo = childFrom + child.nodeSize;
      offset += child.nodeSize;
      const sayMark = child.isText ? promptRichTextSchema.marks.say.isInSet(child.marks) : undefined;
      const who = sayMark ? normalizeAssetName(String(sayMark.attrs.who ?? "")) : "";
      if (child.isText && sayMark && who) {
        if (active && active.who === who && active.to === childFrom) {
          active.to = childTo;
          active.text += child.text ?? "";
        } else {
          if (active && hasSpokenText(active.text)) spans.push(active);
          active = { from: childFrom, to: childTo, who, text: child.text ?? "" };
        }
      } else if (active) {
        if (hasSpokenText(active.text)) spans.push(active);
        active = null;
      }
    }
    if (active && hasSpokenText(active.text)) spans.push(active);
    return false;
  });
  return spans;
}

export function collectDocMentions(doc: PMNode): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  doc.descendants((node) => {
    if (node.type === promptRichTextSchema.nodes.mention) {
      const name = normalizeAssetName(String(node.attrs.name ?? ""));
      if (name && !seen.has(name)) {
        seen.add(name);
        out.push(name);
      }
    }
    return true;
  });
  return out;
}

const EXTRACT_JOINERS = new Set([..."，,、；;：:"]);
const EXTRACT_SEPARATORS = new Set([..."，,、；;：:。.！!？?"]);
const EXTRACT_SPACES = new Set([..." \t\u3000"]);
const EXTRACT_NARRATOR_BOUNDARY = new Set([..."。！？；，、,.!?;"]);
// eslint-disable-next-line no-control-regex -- 对齐 Python str.isspace() 的行内空白
const EXTRACT_INLINE_SPACE_RE = /[\s\x1f]/u;

function stripTrailingLegacyNarratorLabel(piece: string): string {
  let head = piece.length;
  while (head > 0 && EXTRACT_INLINE_SPACE_RE.test(piece[head - 1])) head -= 1;
  if (head === 0 || !":：".includes(piece[head - 1])) return piece;
  head -= 1;
  while (head > 0 && EXTRACT_INLINE_SPACE_RE.test(piece[head - 1])) head -= 1;
  const beforeColon = piece.slice(0, head);
  for (const label of ["旁白", "画外音"] as const) {
    if (!beforeColon.endsWith(label)) continue;
    const pos = head - label.length;
    if (pos === 0 || EXTRACT_INLINE_SPACE_RE.test(piece[pos - 1]) || EXTRACT_NARRATOR_BOUNDARY.has(piece[pos - 1])) {
      return piece.slice(0, pos);
    }
  }
  return piece;
}

function trimLeadingInlineSpace(value: string): string {
  let i = 0;
  while (i < value.length && EXTRACT_INLINE_SPACE_RE.test(value[i])) i += 1;
  return value.slice(i);
}

function trimTrailingInlineSpace(value: string): string {
  let end = value.length;
  while (end > 0 && EXTRACT_INLINE_SPACE_RE.test(value[end - 1])) end -= 1;
  return value.slice(0, end);
}

function joinExtractedLinePieces(pieces: Array<string | null>): string {
  let rendered = "";
  let dropped = false;
  for (const rawPiece of pieces) {
    if (rawPiece === null) {
      dropped = true;
      continue;
    }
    let piece = rawPiece;
    if (dropped) {
      dropped = false;
      const head = trimTrailingInlineSpace(rendered);
      if (!head || EXTRACT_SEPARATORS.has(head[head.length - 1])) {
        rendered = head;
        let i = 0;
        while (i < piece.length && (EXTRACT_SEPARATORS.has(piece[i]) || EXTRACT_SPACES.has(piece[i]))) i += 1;
        piece = piece.slice(i);
      } else if (rendered.length > 0 && EXTRACT_INLINE_SPACE_RE.test(rendered[rendered.length - 1])) {
        rendered = head;
        piece = trimLeadingInlineSpace(piece);
        if (piece && !EXTRACT_SEPARATORS.has(piece[0])) {
          rendered += " ";
        }
      } else if (piece.startsWith("@") && /[A-Za-z0-9._%+-]$/u.test(rendered)) {
        rendered += " ";
      }
    }
    rendered += piece;
  }
  if (dropped) {
    let end = rendered.length;
    while (end > 0 && (EXTRACT_JOINERS.has(rendered[end - 1]) || EXTRACT_SPACES.has(rendered[end - 1]))) {
      end -= 1;
    }
    rendered = rendered.slice(0, end);
  }
  return trimTrailingInlineSpace(trimLeadingInlineSpace(rendered));
}

export function extractLegacyVoiceoverFromPrompt(
  rawPrompt: string,
): { cleanedPrompt: string; voiceover: string } | null {
  if (!rawPrompt) return null;
  const rawLines = splitScriptLines(rawPrompt);
  const extracted: string[] = [];
  const nextLines: string[] = [];

  for (const line of rawLines) {
    const parts = splitSpeechLine(line);
    let lineChanged = false;
    const keptParts: Array<string | null> = [];
    for (const part of parts) {
      if (isSpeechMark(part) && !part.speaker && part.syntax === "legacy") {
        const prev = keptParts.at(-1);
        if (typeof prev === "string") {
          const stripped = stripTrailingLegacyNarratorLabel(prev);
          if (stripped) keptParts[keptParts.length - 1] = stripped;
          else keptParts.pop();
        }
        extracted.push(part.text.trim());
        keptParts.push(null);
        lineChanged = true;
      } else {
        keptParts.push(isSpeechMark(part) ? part.raw : part);
      }
    }
    const rebuilt = lineChanged ? joinExtractedLinePieces(keptParts) : line;
    if (!lineChanged || rebuilt) nextLines.push(rebuilt);
  }

  if (extracted.length === 0) return null;
  return {
    cleanedPrompt: nextLines.join("\n").trim(),
    voiceover: extracted.filter(Boolean).join("\n"),
  };
}
