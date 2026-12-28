import { getSchema, Mark, mergeAttributes, type JSONContent } from "@tiptap/core";
import Document from "@tiptap/extension-document";
import Mention from "@tiptap/extension-mention";
import Paragraph from "@tiptap/extension-paragraph";
import Text from "@tiptap/extension-text";
import { deleteSelection } from "@tiptap/pm/commands";
import type { Mark as PMMark, Node as PMNode, Schema } from "@tiptap/pm/model";
import { NodeSelection } from "@tiptap/pm/state";
import {
  escapePlainPromptText,
  formatReferenceName,
  formatSayTag,
  hasSpokenText,
  isSpeechMark,
  MENTION_RE,
  mentionNameFromMatch,
  normalizeAssetName,
  normalizePromptSource,
  speakerReferenceOf,
  splitSpeechLine,
  unescapeSpeechXml,
} from "@/utils/reference-mentions";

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

export const PromptParagraph = Paragraph.configure({
  HTMLAttributes: {
    class: "m-0 min-h-[1.5rem]",
  },
});

export const PromptMention = Mention.extend({
  name: "mention",
  selectable: true,
  marks: "",

  addAttributes() {
    return {
      name: {
        default: "",
        parseHTML: (el) => normalizeAssetName(el.getAttribute("data-mention") ?? ""),
        renderHTML: (attrs) => ({ "data-mention": String(attrs.name ?? "") }),
      },
      raw: {
        default: "",
        parseHTML: (el) => el.getAttribute("data-raw") ?? "",
        renderHTML: (attrs) => ({ "data-raw": String(attrs.raw ?? "") }),
      },
    };
  },

  parseHTML() {
    return [{ tag: "span[data-mention]" }];
  },

  renderHTML({ node, HTMLAttributes }) {
    const name = normalizeAssetName(String(node.attrs.name ?? ""));
    const raw = formatMentionToken(name, String(node.attrs.raw ?? ""));
    return [
      "span",
      mergeAttributes(this.options.HTMLAttributes, HTMLAttributes, {
        "data-mention": name,
        "data-raw": raw,
        "data-testid": `mention-pill-${name}`,
        contenteditable: "false",
        class:
          "ar-mention-pill mx-0.5 inline-flex cursor-pointer items-center rounded-md border px-1.5 py-0.5 align-baseline text-xs leading-5 font-medium select-none",
      }),
      `@${formatReferenceName(name)}`,
    ];
  },

  renderText({ node }) {
    const name = normalizeAssetName(String(node.attrs.name ?? ""));
    return formatMentionToken(name, String(node.attrs.raw ?? ""));
  },

  addKeyboardShortcuts() {
    return {
      Backspace: () =>
        this.editor.commands.command(({ state, dispatch }) => {
          if (!state.selection.empty) return deleteSelection(state, dispatch);
          const { $from } = state.selection;
          if ($from.nodeBefore?.type.name === this.name) {
            dispatch?.(state.tr.setSelection(NodeSelection.create(state.doc, $from.pos - $from.nodeBefore.nodeSize)));
            return true;
          }
          return false;
        }),
      Delete: () =>
        this.editor.commands.command(({ state, dispatch }) => {
          if (!state.selection.empty) return deleteSelection(state, dispatch);
          const { $from } = state.selection;
          if ($from.nodeAfter?.type.name === this.name) {
            dispatch?.(state.tr.setSelection(NodeSelection.create(state.doc, $from.pos)));
            return true;
          }
          return false;
        }),
    };
  },
});

export const SayMark = Mark.create({
  name: "say",
  inclusive: false,
  keepOnSplit: false,
  excludes: "say",

  addAttributes() {
    return {
      who: {
        default: "",
        parseHTML: (el) => normalizeAssetName(el.getAttribute("data-say-who") ?? ""),
        renderHTML: (attrs) => {
          const who = normalizeAssetName(String(attrs.who ?? ""));
          return { "data-say-who": who, title: who };
        },
      },
      spanId: {
        default: 0,
        parseHTML: (el) => Number(el.getAttribute("data-say-id") ?? 0) || 0,
        renderHTML: (attrs) => ({ "data-say-id": String(attrs.spanId ?? 0) }),
      },
    };
  },

  parseHTML() {
    return [{ tag: "span[data-say-who]" }];
  },

  renderHTML({ HTMLAttributes }) {
    return [
      "span",
      mergeAttributes(HTMLAttributes, {
        class:
          "ar-say-span rounded-md bg-asset-character/12 px-1 py-0.5 text-foreground underline decoration-asset-character/55 decoration-2 underline-offset-4",
      }),
      0,
    ];
  },

  addKeyboardShortcuts() {
    return {
      ArrowRight: () =>
        this.editor.commands.command(({ state, dispatch }) => {
          if (!state.selection.empty) return false;
          const activeSay = state.storedMarks?.find((m) => m.type.name === this.name);
          if (!activeSay) return false;
          const { $from } = state.selection;
          if ($from.nodeAfter?.marks.some((m) => m.eq(activeSay))) return false;
          dispatch?.(state.tr.setStoredMarks([]));
          return true;
        }),
    };
  },
});

export const promptBaseExtensions = [Document, PromptParagraph, Text, PromptMention, SayMark];

export const promptRichTextSchema = getSchema(promptBaseExtensions);

export interface ParsePromptOptions {
  parseMentions?: boolean;
}

export function createMentionNode(name: string, raw?: string, schema: Schema = promptRichTextSchema): PMNode {
  const normalized = normalizeAssetName(name);
  return schema.nodes.mention.create({
    name: normalized,
    raw: formatMentionToken(normalized, raw),
  });
}

let nextSaySpanId = 1_000_000;

export function createSayMark(who: string, schema: Schema = promptRichTextSchema, spanId?: number): PMMark {
  const normalized = normalizeAssetName(who).replaceAll("\n", " ");
  const resolvedSpanId = spanId ?? (nextSaySpanId += 1);
  return schema.marks.say.create({ who: normalized, spanId: resolvedSpanId });
}

function appendPlainContent(out: JSONContent[], rawSlice: string, parseMentions: boolean): void {
  if (!rawSlice) return;
  if (!parseMentions) {
    const plain = unescapeSpeechXml(rawSlice);
    if (plain) out.push({ type: "text", text: plain });
    return;
  }
  let cursor = 0;
  for (const match of rawSlice.matchAll(MENTION_RE)) {
    const start = match.index ?? 0;
    if (start > cursor) {
      const before = unescapeSpeechXml(rawSlice.slice(cursor, start));
      if (before) out.push({ type: "text", text: before });
    }
    const name = normalizeAssetName(mentionNameFromMatch(match));
    if (name) {
      out.push({
        type: "mention",
        attrs: { name, raw: formatMentionToken(name, match[0]) },
      });
    } else {
      const literal = unescapeSpeechXml(match[0]);
      if (literal) out.push({ type: "text", text: literal });
    }
    cursor = start + match[0].length;
  }
  if (cursor < rawSlice.length) {
    const tail = unescapeSpeechXml(rawSlice.slice(cursor));
    if (tail) out.push({ type: "text", text: tail });
  }
}

export function parsePromptToContent(rawPrompt: string, options?: ParsePromptOptions): JSONContent {
  const parseMentions = options?.parseMentions ?? true;
  const normalized = normalizePromptSource(rawPrompt);
  if (!normalized) {
    return { type: "doc", content: [{ type: "paragraph" }] };
  }
  let nextSpanId = 1;
  const content: JSONContent[] = normalized.split("\n").map((line) => {
    const inline: JSONContent[] = [];
    for (const part of splitSpeechLine(line)) {
      if (!isSpeechMark(part)) {
        appendPlainContent(inline, part, parseMentions);
        continue;
      }
      const who = normalizeAssetName(speakerReferenceOf(part)).replaceAll("\n", " ");
      if (who && part.text) {
        const spanId = nextSpanId;
        nextSpanId += 1;
        inline.push({
          type: "text",
          text: part.text,
          marks: [{ type: "say", attrs: { who, spanId } }],
        });
      }
    }
    return inline.length > 0 ? { type: "paragraph", content: inline } : { type: "paragraph" };
  });
  return { type: "doc", content };
}

export function parsePromptToDoc(rawPrompt: string, options?: ParsePromptOptions): PMNode {
  return promptRichTextSchema.nodeFromJSON(parsePromptToContent(rawPrompt, options));
}

function serializeParagraph(paragraph: PMNode): string {
  const pieces: string[] = [];
  let pendingSayWho: string | null = null;
  let pendingSayId: number | null = null;
  let pendingSayText = "";

  const flushSay = () => {
    if (pendingSayWho === null) return;
    if (hasSpokenText(pendingSayText)) {
      pieces.push(formatSayTag(pendingSayWho, pendingSayText));
    } else if (pendingSayText) {
      pieces.push(escapePlainPromptText(pendingSayText));
    }
    pendingSayWho = null;
    pendingSayId = null;
    pendingSayText = "";
  };

  paragraph.forEach((child) => {
    if (child.type.name === "mention") {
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
    const text = normalizePromptSource(child.text ?? "").replace(/\n+/g, " ");
    if (!text) return;
    const sayMark = child.marks.find((m) => m.type.name === "say");
    const who = sayMark ? normalizeAssetName(String(sayMark.attrs.who ?? "")) : "";
    if (sayMark && who) {
      const spanId = Number(sayMark.attrs.spanId ?? 0) || 0;
      if (pendingSayWho === who && pendingSayId === spanId) {
        pendingSayText += text;
      } else {
        flushSay();
        pendingSayWho = who;
        pendingSayId = spanId;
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
    if (node.type.name === "paragraph") {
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
    if (node.type.name !== "paragraph") return true;
    let active: (SaySpanRange & { spanId: number }) | null = null;
    let offset = 0;
    for (let i = 0; i < node.childCount; i += 1) {
      const child = node.child(i);
      const childFrom = pos + 1 + offset;
      const childTo = childFrom + child.nodeSize;
      offset += child.nodeSize;
      const sayMark = child.isText ? child.marks.find((m) => m.type.name === "say") : undefined;
      const who = sayMark ? normalizeAssetName(String(sayMark.attrs.who ?? "")) : "";
      if (child.isText && sayMark && who) {
        const spanId = Number(sayMark.attrs.spanId ?? 0) || 0;
        if (active && active.who === who && active.spanId === spanId && active.to === childFrom) {
          active.to = childTo;
          active.text += child.text ?? "";
        } else {
          if (active && hasSpokenText(active.text)) {
            spans.push({ from: active.from, to: active.to, who: active.who, text: active.text });
          }
          active = { from: childFrom, to: childTo, who, spanId, text: child.text ?? "" };
        }
      } else if (active) {
        if (hasSpokenText(active.text)) {
          spans.push({ from: active.from, to: active.to, who: active.who, text: active.text });
        }
        active = null;
      }
    }
    if (active && hasSpokenText(active.text)) {
      spans.push({ from: active.from, to: active.to, who: active.who, text: active.text });
    }
    return false;
  });
  return spans;
}

export function collectDocMentions(doc: PMNode): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  doc.descendants((node) => {
    if (node.type.name === "mention") {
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
