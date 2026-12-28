import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { AtSign, Check, MessageSquarePlus, Mic, X } from "lucide-react";
import { Extension } from "@tiptap/core";
import Document from "@tiptap/extension-document";
import Text from "@tiptap/extension-text";
import { Placeholder, UndoRedo } from "@tiptap/extensions";
import { Slice, type Node as PMNode } from "@tiptap/pm/model";
import { NodeSelection, Plugin, PluginKey, TextSelection } from "@tiptap/pm/state";
import { Decoration, DecorationSet, type EditorView } from "@tiptap/pm/view";
import { EditorContent, useEditor } from "@tiptap/react";
import { exitSuggestion, type SuggestionMatch, type SuggestionProps, type Trigger } from "@tiptap/suggestion";
import { cn } from "cn";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent } from "@/components/ui/popover";
import { assetColor } from "@/utils/asset-colors";
import {
  collectSaySpans,
  createMentionNode,
  createSayMark,
  parsePromptToContent,
  parsePromptToDoc,
  PromptMention,
  PromptParagraph,
  SayMark,
  serializeDocToPrompt,
} from "@/utils/prompt-richtext-doc";
import {
  formatReferenceName,
  hasSayTag,
  MENTION_RE,
  normalizeAssetName,
  splitDerivativeReference,
  type MentionLookup,
} from "@/utils/reference-mentions";
import type { AssetKind } from "@/types/generation/reference-video";
import { MENTION_PICKER_DEFAULT_ID, MentionPicker, type MentionCandidate } from "./ShotMentionPicker";

const DECORATION_PLUGIN_KEY = new PluginKey("rich-prompt-decorations");
const MENTION_SUGGESTION_KEY = new PluginKey("rich-prompt-mention-suggestion");

interface PromptRuntimeStorage {
  lookup: MentionLookup;
  hasAnyAssets: boolean;
  enableMentions: boolean;
  disabled: boolean;
}

function getRuntimeStorage(storage: unknown): PromptRuntimeStorage {
  const bucket = (storage as { richPromptRuntime?: PromptRuntimeStorage } | undefined)?.richPromptRuntime;
  return (
    bucket ?? {
      lookup: EMPTY_LOOKUP,
      hasAnyAssets: false,
      enableMentions: true,
      disabled: false,
    }
  );
}

function findUniformSayMark(doc: PMNode, from: number, to: number) {
  if (to <= from) return null;
  let uniform: ReturnType<typeof createSayMark> | null = null;
  let invalid = false;
  let blocks = 0;
  doc.nodesBetween(from, to, (node) => {
    if (invalid) return false;
    if (node.isTextblock) {
      blocks += 1;
      if (blocks > 1) invalid = true;
      return !invalid;
    }
    if (!node.isLeaf) return true;
    if (!node.isText) {
      invalid = true;
      return false;
    }
    const say = node.marks.find((m) => m.type.name === "say");
    const who = say ? String(say.attrs.who ?? "") : "";
    if (!say || !who || (uniform !== null && String(uniform.attrs.who ?? "") !== who)) {
      invalid = true;
      return false;
    }
    uniform = say;
    return true;
  });
  return invalid ? null : uniform;
}

function matchAtSuggestion({ $position }: Trigger): SuggestionMatch {
  if (!$position.parent.isTextblock) return null;
  const nodeBefore = $position.nodeBefore;
  if (!nodeBefore?.isText || nodeBefore.marks.some((m) => m.type.name === "say")) return null;
  const text = nodeBefore.text ?? "";
  for (let i = text.length - 1; i >= 0; i -= 1) {
    const ch = text[i];
    if (ch === "@") {
      if (i > 0 && /\w/.test(text[i - 1] ?? "")) return null;
      const rawQuery = text.slice(i + 1);
      const wrapped = rawQuery.startsWith("[");
      if (!wrapped && !/^[\p{L}\p{M}\p{N}_/]*$/u.test(rawQuery)) return null;
      const tokenLen = text.length - i;
      return {
        range: { from: $position.pos - tokenLen, to: $position.pos },
        query: wrapped ? rawQuery.slice(1) : rawQuery,
        text: text.slice(i),
      };
    }
    if (ch === "]" || /\s/.test(ch)) return null;
  }
  return null;
}

function createSpeakerBadgeElement(
  span: { from: number; to: number; who: string },
  lookup: MentionLookup,
  hasAnyAssets: boolean,
): HTMLButtonElement {
  const registered = !hasAnyAssets || (Object.hasOwn(lookup, span.who) && lookup[span.who] === "character");
  const palette = assetColor(registered ? "character" : "unknown");
  const btn = document.createElement("button");
  btn.type = "button";
  btn.tabIndex = -1;
  btn.contentEditable = "false";
  btn.setAttribute("data-testid", "say-speaker-badge");
  btn.setAttribute("data-say-from", String(span.from));
  btn.setAttribute("data-say-to", String(span.to));
  btn.setAttribute("data-say-who", span.who);
  btn.className = [
    "ar-say-badge mr-1 inline-flex cursor-pointer items-center gap-1 rounded-md border px-1.5 py-0.5 align-baseline text-xs leading-4 font-medium select-none transition-colors hover:brightness-95",
    palette.textClass,
    palette.bgClass,
    palette.borderClass,
  ].join(" ");

  const label = document.createElement("span");
  label.textContent = formatReferenceName(span.who);
  const caret = document.createElement("span");
  caret.setAttribute("aria-hidden", "true");
  caret.className = "opacity-70";
  caret.textContent = "▾";
  btn.append(label, caret);
  return btn;
}

function buildDecorations(doc: PMNode, lookup: MentionLookup, hasAnyAssets: boolean): DecorationSet {
  const decorations: Decoration[] = [];
  doc.descendants((node, pos) => {
    if (node.type.name === "mention") {
      const name = normalizeAssetName(String(node.attrs.name ?? ""));
      const kind = Object.hasOwn(lookup, name) ? lookup[name] : "unknown";
      const palette = assetColor(kind);
      decorations.push(
        Decoration.node(pos, pos + node.nodeSize, {
          class: `${palette.textClass} ${palette.bgClass} ${palette.borderClass}`,
        }),
      );
      return false;
    }
    return true;
  });
  for (const span of collectSaySpans(doc)) {
    decorations.push(
      Decoration.widget(span.from, () => createSpeakerBadgeElement(span, lookup, hasAnyAssets), {
        side: -1,
        key: `say-badge-${span.from}-${span.to}-${span.who}-${Object.hasOwn(lookup, span.who)}`,
        stopEvent: () => true,
      }),
    );
  }
  return DecorationSet.create(doc, decorations);
}

const RichPromptRuntimeExtension = Extension.create<Record<string, never>, PromptRuntimeStorage>({
  name: "richPromptRuntime",

  addStorage() {
    return {
      lookup: EMPTY_LOOKUP,
      hasAnyAssets: false,
      enableMentions: true,
      disabled: false,
    };
  },

  addProseMirrorPlugins() {
    const runtime = this.storage;
    return [
      new Plugin({
        key: DECORATION_PLUGIN_KEY,
        state: {
          init: (_, state) => buildDecorations(state.doc, runtime.lookup, runtime.hasAnyAssets),
          apply: (tr, oldSet, _oldState, newState) =>
            tr.docChanged || tr.getMeta(DECORATION_PLUGIN_KEY)
              ? buildDecorations(newState.doc, runtime.lookup, runtime.hasAnyAssets)
              : oldSet,
        },
        props: {
          decorations(state) {
            return DECORATION_PLUGIN_KEY.getState(state) as DecorationSet | undefined;
          },
        },
      }),
    ];
  },
});

type SpeakerMenuTarget =
  | { mode: "insert"; anchor: HTMLElement }
  | { mode: "wrap"; from: number; to: number; anchor: HTMLElement }
  | { mode: "edit"; from: number; to: number; currentWho: string; anchor: HTMLElement };

interface ActiveSuggestion {
  range: { from: number; to: number };
  query: string;
  anchor: HTMLElement | null;
}

export interface RichPromptEditorProps {
  value: string;
  onChange: (next: string) => void;
  lookup?: MentionLookup;
  candidates?: Partial<Record<AssetKind, MentionCandidate[]>>;
  characterOptions?: MentionCandidate[];
  enableMentions?: boolean;
  enableSpeech?: boolean;
  projectName?: string;
  placeholder?: string;
  ariaLabel: string;
  ariaDescribedBy?: string;
  disabled?: boolean;
  compact?: boolean;
  className?: string;
}

const EMPTY_LOOKUP: MentionLookup = Object.create(null) as MentionLookup;
const EMPTY_CANDIDATES: Partial<Record<AssetKind, MentionCandidate[]>> = {};

function buildEditorAttributes(opts: {
  enableMentions: boolean;
  ariaLabel: string;
  ariaDescribedBy?: string;
  disabled: boolean;
  compact: boolean;
  hasSuggestion: boolean;
  activeOptionId: string | null;
}): Record<string, string> {
  const attrs: Record<string, string> = {
    style: "white-space: pre-wrap;",
    role: opts.enableMentions ? "combobox" : "textbox",
    "aria-multiline": "true",
    "aria-label": opts.ariaLabel,
    spellcheck: "false",
    class: cn(
      "ar-prosemirror w-full px-3 py-2.5 font-sans text-sm leading-6 break-words whitespace-pre-wrap outline-none",
      "[&_.ProseMirror-selectednode]:ring-2 [&_.ProseMirror-selectednode]:ring-ring [&_.ProseMirror-selectednode]:ring-offset-1",
      opts.compact ? "min-h-20" : "min-h-48",
      opts.disabled && "cursor-not-allowed opacity-70",
    ),
  };
  if (opts.enableMentions) {
    attrs["aria-expanded"] = String(opts.hasSuggestion);
    attrs["aria-controls"] = MENTION_PICKER_DEFAULT_ID;
    attrs["aria-autocomplete"] = "list";
    if (opts.hasSuggestion && opts.activeOptionId) {
      attrs["aria-activedescendant"] = opts.activeOptionId;
    }
  }
  if (opts.ariaDescribedBy) attrs["aria-describedby"] = opts.ariaDescribedBy;
  if (opts.disabled) attrs["aria-disabled"] = "true";
  return attrs;
}

export function RichPromptEditor({
  value,
  onChange,
  lookup = EMPTY_LOOKUP,
  candidates = EMPTY_CANDIDATES,
  characterOptions,
  enableMentions = true,
  enableSpeech = true,
  projectName,
  placeholder = "",
  ariaLabel,
  ariaDescribedBy,
  disabled = false,
  compact = false,
  className,
}: RichPromptEditorProps) {
  const { t } = useTranslation("dashboard");
  const editorDomRef = useRef<HTMLElement | null>(null);
  const insertSayBtnRef = useRef<HTMLButtonElement>(null);
  const wrapSayBtnRef = useRef<HTMLButtonElement>(null);

  const lastEmittedRef = useRef<string>(value);
  const recentEmittedRef = useRef<Set<string>>(new Set([value]));
  const recordEmission = useCallback((emitted: string) => {
    lastEmittedRef.current = emitted;
    recentEmittedRef.current.add(emitted);
    if (recentEmittedRef.current.size > 32) {
      const oldest = recentEmittedRef.current.values().next().value;
      if (oldest !== undefined) recentEmittedRef.current.delete(oldest);
    }
  }, []);
  const onChangeRef = useRef(onChange);
  const disabledRef = useRef(disabled);
  const enableMentionsRef = useRef(enableMentions);
  const mentionPreviewOpenRef = useRef(false);

  const resolvedCharacters = useMemo(
    () => characterOptions ?? candidates.character ?? [],
    [characterOptions, candidates.character],
  );
  const hasAnyAssets = useMemo(
    () => Object.keys(lookup).length > 0 || resolvedCharacters.length > 0,
    [lookup, resolvedCharacters.length],
  );

  const [suggestion, setSuggestion] = useState<ActiveSuggestion | null>(null);
  const suggestionRef = useRef<ActiveSuggestion | null>(null);
  const [activeOptionId, setActiveOptionId] = useState<string | null>(null);
  const [selectionRange, setSelectionRange] = useState<{ from: number; to: number } | null>(null);
  const [speakerMenu, setSpeakerMenu] = useState<SpeakerMenuTarget | null>(null);
  const [customSpeaker, setCustomSpeaker] = useState("");

  useLayoutEffect(() => {
    onChangeRef.current = onChange;
    disabledRef.current = disabled;
    enableMentionsRef.current = enableMentions;
    suggestionRef.current = suggestion;
  });

  const handleSuggestionChange = useCallback((event: SuggestionProps) => {
    setSuggestion({
      range: event.range,
      query: event.query,
      anchor: (event.decorationNode as HTMLElement | null) ?? event.editor.view.dom,
    });
  }, []);

  const extensions = useMemo(
    () => [
      Document,
      PromptParagraph,
      Text,
      UndoRedo,
      SayMark,
      Placeholder.configure({
        placeholder,
        emptyNodeClass:
          "before:pointer-events-none before:float-left before:h-0 before:text-muted-foreground before:content-[attr(data-placeholder)]",
      }),
      PromptMention.configure({
        suggestion: {
          pluginKey: MENTION_SUGGESTION_KEY,
          char: "@",
          findSuggestionMatch: matchAtSuggestion,
          allow: ({ editor: instance, state, range }) => {
            const runtime = getRuntimeStorage(instance.storage);
            return (
              runtime.enableMentions &&
              !runtime.disabled &&
              !state.doc.rangeHasMark(range.from, range.to, state.schema.marks.say) &&
              !state.selection.$from.marks().some((m) => m.type.name === "say")
            );
          },
          render: () => ({
            onStart: handleSuggestionChange,
            onUpdate: handleSuggestionChange,
            onExit: () => {
              setSuggestion(null);
              setActiveOptionId(null);
            },
          }),
        },
      }),
      RichPromptRuntimeExtension,
    ],
    [handleSuggestionChange, placeholder],
  );

  const baseEditorCallbacks = useMemo(
    () => ({
      clipboardTextSerializer(slice: Slice) {
        const schema = slice.content.firstChild?.type.schema;
        if (!schema) return "";
        const wrapper = schema.nodes.doc.create(
          null,
          slice.content.firstChild?.type.name === "paragraph"
            ? slice.content
            : [schema.nodes.paragraph.create(null, slice.content)],
        );
        return serializeDocToPrompt(wrapper);
      },
      handleTextInput(view: EditorView, from: number, to: number, text: string) {
        const sayType = view.state.schema.marks.say;
        const activeSay =
          view.state.storedMarks?.find((m) => m.type === sayType) ?? findUniformSayMark(view.state.doc, from, to);
        if (activeSay) {
          const tr = view.state.tr
            .insertText(text, from, to)
            .addMark(from, from + text.length, activeSay)
            .setStoredMarks([activeSay]);
          view.dispatch(tr.scrollIntoView());
          return true;
        }
        if (to > from && view.state.doc.rangeHasMark(from, to, sayType)) {
          const tr = view.state.tr
            .insertText(text, from, to)
            .removeMark(from, from + text.length, sayType)
            .setStoredMarks([]);
          view.dispatch(tr.scrollIntoView());
          return true;
        }
        return false;
      },
      handlePaste(view: EditorView, event: ClipboardEvent) {
        const raw = event.clipboardData?.getData("text/plain");
        if (!raw) return false;
        const hasTokens = hasSayTag(raw) || (enableMentionsRef.current && new RegExp(MENTION_RE.source).test(raw));
        if (!hasTokens) return false;
        const parsed = parsePromptToDoc(raw, { parseMentions: enableMentionsRef.current });
        const remapped = view.state.schema.nodeFromJSON(parsed.toJSON());
        view.dispatch(view.state.tr.replaceSelection(new Slice(remapped.content, 1, 1)).scrollIntoView());
        return true;
      },
      handleClickOn(view: EditorView, _pos: number, node: PMNode, nodePos: number) {
        if (node.type.name === "mention") {
          view.dispatch(view.state.tr.setSelection(NodeSelection.create(view.state.doc, nodePos)));
          return true;
        }
        return false;
      },
      handleDOMEvents: {
        blur(view: EditorView) {
          if (!mentionPreviewOpenRef.current && suggestionRef.current) {
            exitSuggestion(view, MENTION_SUGGESTION_KEY);
          }
          return false;
        },
      },
    }),
    [],
  );

  const editor = useEditor(
    {
      extensions,
      content: parsePromptToContent(value, { parseMentions: enableMentions }),
      editable: !disabled,
      immediatelyRender: true,
      editorProps: {
        ...baseEditorCallbacks,
        attributes: buildEditorAttributes({
          enableMentions,
          ariaLabel,
          ariaDescribedBy,
          disabled,
          compact,
          hasSuggestion: false,
          activeOptionId: null,
        }),
      },
      onCreate({ editor: instance }) {
        editorDomRef.current = instance.view.dom;
        const runtime = getRuntimeStorage(instance.storage);
        runtime.lookup = lookup;
        runtime.hasAnyAssets = hasAnyAssets;
        runtime.enableMentions = enableMentions;
        runtime.disabled = disabled;
        let tr = instance.state.tr.setMeta(DECORATION_PLUGIN_KEY, true);
        tr = tr.setSelection(TextSelection.atEnd(instance.state.doc)).setStoredMarks([]);
        instance.view.updateState(instance.state.apply(tr));
      },
      onUpdate({ editor: instance }) {
        if (instance.view.composing) return;
        const serialized = serializeDocToPrompt(instance.state.doc);
        if (serialized !== lastEmittedRef.current) {
          recordEmission(serialized);
          onChangeRef.current(serialized);
        }
      },
      onSelectionUpdate({ editor: instance }) {
        const { selection, doc } = instance.state;
        if (!selection.empty && !(selection instanceof NodeSelection)) {
          const selected = doc.textBetween(selection.from, selection.to, " ");
          setSelectionRange(selected.trim() ? { from: selection.from, to: selection.to } : null);
        } else {
          setSelectionRange(null);
        }
      },
    },
    [extensions],
  );

  useEffect(() => {
    if (!editor || editor.isDestroyed) return;
    const view = editor.view;
    editorDomRef.current = view.dom;
    const handleCompositionEnd = () => {
      if (editor.isDestroyed) return;
      const serialized = serializeDocToPrompt(editor.state.doc);
      if (serialized !== lastEmittedRef.current) {
        recordEmission(serialized);
        onChangeRef.current(serialized);
      }
    };
    const handleBadgeClick = (event: MouseEvent) => {
      if (disabledRef.current) return;
      const target = (event.target as HTMLElement | null)?.closest<HTMLButtonElement>("[data-testid='say-speaker-badge']");
      if (!target) return;
      event.preventDefault();
      event.stopPropagation();
      const from = Number(target.getAttribute("data-say-from"));
      const to = Number(target.getAttribute("data-say-to"));
      const currentWho = target.getAttribute("data-say-who") ?? "";
      if (Number.isFinite(from) && Number.isFinite(to) && to > from) {
        setCustomSpeaker(currentWho);
        setSpeakerMenu({ mode: "edit", from, to, currentWho, anchor: target });
      }
    };
    view.dom.addEventListener("compositionend", handleCompositionEnd);
    view.dom.parentElement?.addEventListener("click", handleBadgeClick);
    return () => {
      view.dom.removeEventListener("compositionend", handleCompositionEnd);
      view.dom.parentElement?.removeEventListener("click", handleBadgeClick);
    };
  }, [editor, recordEmission]);

  useEffect(() => {
    if (!editor || editor.isDestroyed) return;
    const runtime = getRuntimeStorage(editor.storage);
    runtime.lookup = lookup;
    runtime.hasAnyAssets = hasAnyAssets;
    runtime.enableMentions = enableMentions;
    runtime.disabled = disabled;
    editor.setOptions({
      editable: !disabled,
      editorProps: {
        ...baseEditorCallbacks,
        attributes: buildEditorAttributes({
          enableMentions,
          ariaLabel,
          ariaDescribedBy,
          disabled,
          compact,
          hasSuggestion: Boolean(suggestion),
          activeOptionId,
        }),
      },
    });
    editor.view.dispatch(editor.state.tr.setMeta(DECORATION_PLUGIN_KEY, true));
  }, [
    activeOptionId,
    ariaDescribedBy,
    ariaLabel,
    baseEditorCallbacks,
    compact,
    disabled,
    editor,
    enableMentions,
    hasAnyAssets,
    lookup,
    suggestion,
  ]);

  useEffect(() => {
    if (!editor || editor.isDestroyed) return;
    if (value === lastEmittedRef.current) {
      recentEmittedRef.current.clear();
      recentEmittedRef.current.add(value);
      return;
    }
    if (recentEmittedRef.current.has(value) || serializeDocToPrompt(editor.state.doc) === value) return;
    lastEmittedRef.current = value;
    recentEmittedRef.current.clear();
    recentEmittedRef.current.add(value);
    editor.commands.setContent(parsePromptToContent(value, { parseMentions: enableMentions }), { emitUpdate: false });
    const endTr = editor.state.tr.setSelection(TextSelection.atEnd(editor.state.doc)).setStoredMarks([]);
    editor.view.updateState(editor.state.apply(endTr));
  }, [editor, enableMentions, recordEmission, value]);

  const closeAtPicker = useCallback(() => {
    if (editor && !editor.isDestroyed) {
      exitSuggestion(editor.view, MENTION_SUGGESTION_KEY);
    }
    setSuggestion(null);
    setActiveOptionId(null);
  }, [editor]);

  const insertSayAtRange = useCallback(
    (who: string, replaceFrom: number, replaceTo: number) => {
      if (!editor || editor.isDestroyed) return;
      const normalizedWho = normalizeAssetName(who);
      if (!normalizedWho) return;
      const sample = t("rich_prompt_say_sample");
      const mark = createSayMark(normalizedWho, editor.state.schema);
      const sayNode = editor.state.schema.text(sample, [mark]);
      let tr = editor.state.tr.replaceWith(replaceFrom, replaceTo, sayNode);
      tr = tr.setSelection(TextSelection.create(tr.doc, replaceFrom, replaceFrom + sayNode.nodeSize)).setStoredMarks([mark]);
      editor.view.dispatch(tr.scrollIntoView());
      editor.commands.focus();
    },
    [editor, t],
  );

  const handleMentionSelect = useCallback(
    (ref: { type: AssetKind; name: string }) => {
      const active = suggestionRef.current;
      if (!editor || editor.isDestroyed || !active) {
        closeAtPicker();
        return;
      }
      const pill = createMentionNode(ref.name, undefined, editor.state.schema);
      const space = editor.state.schema.text(" ");
      let tr = editor.state.tr.replaceWith(active.range.from, active.range.to, [pill, space]);
      tr = tr.setSelection(TextSelection.create(tr.doc, active.range.from + pill.nodeSize + space.nodeSize)).setStoredMarks([]);
      editor.view.dispatch(tr.scrollIntoView());
      closeAtPicker();
      editor.commands.focus();
    },
    [closeAtPicker, editor],
  );

  const handleMentionSelectSpeech = useCallback(
    (characterName: string) => {
      const active = suggestionRef.current;
      closeAtPicker();
      if (!active) return;
      insertSayAtRange(characterName, active.range.from, active.range.to);
    },
    [closeAtPicker, insertSayAtRange],
  );

  const applySpeakerChoice = useCallback(
    (rawWho: string) => {
      const who = normalizeAssetName(rawWho);
      const target = speakerMenu;
      if (!editor || editor.isDestroyed || !target || !who) return;
      const mark = createSayMark(who, editor.state.schema);
      const sayType = editor.state.schema.marks.say;

      const wrapRange = (rawFrom: number, rawTo: number) => {
        const maxPos = editor.state.doc.content.size;
        const from = Math.max(0, Math.min(rawFrom, maxPos));
        const to = Math.max(from, Math.min(rawTo, maxPos));
        if (to > from) {
          let tr = editor.state.tr.removeMark(from, to, sayType).addMark(from, to, mark);
          tr = tr.setSelection(TextSelection.create(tr.doc, to)).setStoredMarks([]);
          editor.view.dispatch(tr.scrollIntoView());
        }
        editor.commands.focus();
      };

      if (target.mode === "edit" || target.mode === "wrap") {
        wrapRange(target.from, target.to);
      } else {
        const { from, to } = editor.state.selection;
        if (to > from && !(editor.state.selection instanceof NodeSelection)) {
          wrapRange(from, to);
        } else {
          insertSayAtRange(who, from, to);
        }
      }
      setSpeakerMenu(null);
      setCustomSpeaker("");
    },
    [editor, insertSayAtRange, speakerMenu],
  );

  const unwrapSaySpan = useCallback(() => {
    if (!editor || editor.isDestroyed || !speakerMenu || speakerMenu.mode !== "edit") return;
    const maxPos = editor.state.doc.content.size;
    const from = Math.max(0, Math.min(speakerMenu.from, maxPos));
    const to = Math.max(from, Math.min(speakerMenu.to, maxPos));
    if (to > from) {
      editor.view.dispatch(editor.state.tr.removeMark(from, to, editor.state.schema.marks.say).setStoredMarks([]));
    }
    setSpeakerMenu(null);
    setCustomSpeaker("");
    editor.commands.focus();
  }, [editor, speakerMenu]);

  const handleInsertMentionTrigger = useCallback(() => {
    if (!editor || editor.isDestroyed || disabledRef.current) return;
    const { from, to } = editor.state.selection;
    const prevChar =
      from === to && editor.state.doc.resolve(from).nodeBefore?.isText
        ? (editor.state.doc.resolve(from).nodeBefore?.text ?? "").slice(-1)
        : "";
    const text = prevChar && /\w/.test(prevChar) ? " @" : "@";
    editor.view.dispatch(editor.state.tr.insertText(text, from, to).setStoredMarks([]).scrollIntoView());
    editor.commands.focus();
  }, [editor]);

  const handleMentionPreviewOpenChange = useCallback(
    (isOpen: boolean) => {
      if (isOpen) {
        mentionPreviewOpenRef.current = true;
        return;
      }
      editor?.commands.focus();
      queueMicrotask(() => {
        editor?.commands.focus();
        mentionPreviewOpenRef.current = false;
      });
    },
    [editor],
  );

  return (
    <div
      className={cn(
        "relative flex flex-col rounded-xl border border-input bg-muted/50 transition-colors duration-fast focus-within:border-ring focus-within:ring-3 focus-within:ring-ring/50",
        className,
      )}
    >
      {(enableMentions || enableSpeech) && (
        <div className="flex flex-wrap items-center gap-1.5 border-b border-border/45 px-2.5 py-1.5 text-xs">
          {enableMentions && (
            <Button
              type="button"
              size="xs"
              variant="ghost"
              disabled={disabled}
              data-testid="rich-prompt-insert-mention"
              onMouseDown={(e) => e.preventDefault()}
              onClick={handleInsertMentionTrigger}
              className="h-6 gap-1 rounded-md px-2 text-xs text-muted-foreground hover:text-foreground"
            >
              <AtSign className="size-3" />
              {t("rich_prompt_insert_mention")}
            </Button>
          )}
          {enableSpeech &&
            (selectionRange ? (
              <Button
                ref={wrapSayBtnRef}
                type="button"
                size="xs"
                variant="secondary"
                disabled={disabled}
                data-testid="rich-prompt-wrap-say"
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => {
                  if (!wrapSayBtnRef.current) return;
                  setCustomSpeaker("");
                  setSpeakerMenu({
                    mode: "wrap",
                    from: selectionRange.from,
                    to: selectionRange.to,
                    anchor: wrapSayBtnRef.current,
                  });
                }}
                className="h-6 gap-1 rounded-md bg-primary/15 px-2 text-xs font-medium text-primary hover:bg-primary/20"
              >
                <Mic className="size-3" />
                {t("rich_prompt_wrap_say")}
              </Button>
            ) : (
              <Button
                ref={insertSayBtnRef}
                type="button"
                size="xs"
                variant="ghost"
                disabled={disabled}
                data-testid="rich-prompt-insert-say"
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => {
                  if (!insertSayBtnRef.current) return;
                  setCustomSpeaker("");
                  setSpeakerMenu({ mode: "insert", anchor: insertSayBtnRef.current });
                }}
                className="h-6 gap-1 rounded-md px-2 text-xs text-muted-foreground hover:text-foreground"
              >
                <MessageSquarePlus className="size-3" />
                {t("rich_prompt_insert_say")}
              </Button>
            ))}
          <span className="ml-auto hidden truncate text-[11px] text-muted-foreground/80 sm:inline">
            {t(enableMentions ? "rich_prompt_toolbar_hint_ref" : "rich_prompt_toolbar_hint_sb")}
          </span>
        </div>
      )}

      <EditorContent editor={editor} className="relative flex-1" />

      {enableMentions && suggestion && (
        <MentionPicker
          open
          query={suggestion.query}
          candidates={candidates}
          projectName={projectName}
          anchorElement={suggestion.anchor}
          returnFocusRef={editorDomRef}
          onPreviewOpenChange={handleMentionPreviewOpenChange}
          onSelect={handleMentionSelect}
          onSelectSpeech={enableSpeech ? handleMentionSelectSpeech : undefined}
          onClose={closeAtPicker}
          onActiveChange={setActiveOptionId}
        />
      )}

      <Popover
        open={Boolean(speakerMenu)}
        onOpenChange={(nextOpen) => {
          if (!nextOpen) {
            setSpeakerMenu(null);
            setCustomSpeaker("");
          }
        }}
      >
        <PopoverContent
          anchor={speakerMenu?.anchor}
          align="start"
          sideOffset={6}
          className="glass-surface w-64 overflow-hidden rounded-2xl p-2"
        >
          <div className="space-y-2">
            <div className="px-1.5 text-xs font-medium text-muted-foreground">
              {t("rich_prompt_change_speaker")}
            </div>
            {resolvedCharacters.length > 0 ? (
              <div role="menu" className="max-h-48 space-y-0.5 overflow-y-auto">
                {resolvedCharacters.map((char) => {
                  const isCurrent = speakerMenu?.mode === "edit" && speakerMenu.currentWho === char.name;
                  return (
                    <button
                      key={char.name}
                      type="button"
                      role="menuitem"
                      data-testid={`speaker-option-${char.name}`}
                      onMouseDown={(e) => e.preventDefault()}
                      onClick={() => applySpeakerChoice(char.name)}
                      className={cn(
                        "flex w-full cursor-pointer items-center gap-2 rounded-lg px-2 py-1.5 text-left text-xs transition-colors",
                        isCurrent
                          ? "bg-primary/15 font-medium text-foreground"
                          : "text-subtle-foreground hover:bg-muted",
                      )}
                    >
                      <span className="size-2 shrink-0 rounded-full bg-asset-character" />
                      <span className="min-w-0 flex-1 truncate">{formatReferenceName(char.name)}</span>
                      {splitDerivativeReference(char.name)[1] && (
                        <span className="shrink-0 rounded-sm bg-primary/15 px-1 py-0.5 text-[10px] font-medium text-primary">
                          {t("reference_picker_derivative_tag")}
                        </span>
                      )}
                      {isCurrent && <Check className="size-3.5 shrink-0 text-primary" />}
                    </button>
                  );
                })}
              </div>
            ) : (
              <p className="px-1.5 text-xs text-muted-foreground">{t("rich_prompt_no_characters")}</p>
            )}

            <form
              onSubmit={(e) => {
                e.preventDefault();
                if (customSpeaker.trim()) applySpeakerChoice(customSpeaker);
              }}
              className="border-t border-border/50 pt-2"
            >
              <Input
                value={customSpeaker}
                onChange={(e) => setCustomSpeaker(e.target.value)}
                placeholder={t("rich_prompt_custom_speaker")}
                aria-label={t("script_speaker")}
                className="h-7 text-xs"
              />
            </form>

            {speakerMenu?.mode === "edit" && (
              <div className="border-t border-border/50 pt-1.5">
                <Button
                  type="button"
                  size="xs"
                  variant="ghost"
                  data-testid="rich-prompt-unwrap-say"
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={unwrapSaySpan}
                  className="w-full justify-start gap-1.5 text-xs text-destructive hover:text-destructive"
                >
                  <X className="size-3.5" />
                  {t("rich_prompt_unwrap_say")}
                </Button>
              </div>
            )}
          </div>
        </PopoverContent>
      </Popover>
    </div>
  );
}
