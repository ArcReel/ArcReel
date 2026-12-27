import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { AtSign, Check, MessageSquarePlus, Mic, X } from "lucide-react";
import { baseKeymap, deleteSelection } from "prosemirror-commands";
import { history, redo, undo } from "prosemirror-history";
import { keymap } from "prosemirror-keymap";
import { Slice, type Node as PMNode } from "prosemirror-model";
import { EditorState, NodeSelection, Plugin, PluginKey, TextSelection, type Transaction } from "prosemirror-state";
import { Decoration, DecorationSet, EditorView } from "prosemirror-view";
import "prosemirror-view/style/prosemirror.css";
import { cn } from "cn";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent } from "@/components/ui/popover";
import { assetColor } from "@/utils/asset-colors";
import {
  collectSaySpans,
  createMentionNode,
  createSayMark,
  parsePromptToDoc,
  promptRichTextSchema,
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

interface AtTriggerMatch {
  from: number;
  to: number;
  query: string;
}

function findUniformSayMarkInRange(doc: PMNode, from: number, to: number) {
  if (to <= from) return null;
  let uniform: ReturnType<typeof createSayMark> | null = null;
  let invalid = false;
  let blockCount = 0;
  doc.nodesBetween(from, to, (node) => {
    if (invalid) return false;
    if (node.isTextblock) {
      blockCount += 1;
      if (blockCount > 1) {
        invalid = true;
        return false;
      }
      return true;
    }
    if (!node.isLeaf) return true;
    if (!node.isText) {
      invalid = true;
      return false;
    }
    const m = promptRichTextSchema.marks.say.isInSet(node.marks);
    if (!m) {
      invalid = true;
      return false;
    }
    if (!uniform) {
      uniform = m;
    } else if (String(uniform.attrs.who ?? "") !== String(m.attrs.who ?? "")) {
      invalid = true;
      return false;
    }
    return true;
  });
  return invalid ? null : uniform;
}

function detectAtTrigger(state: EditorState): AtTriggerMatch | null {
  if (!state.selection.empty) return null;
  const { $from } = state.selection;
  if (!$from.parent.isTextblock) return null;
  const sayInCursor = promptRichTextSchema.marks.say.isInSet($from.marks());
  if (sayInCursor) return null;

  const nodeBefore = $from.nodeBefore;
  if (!nodeBefore || !nodeBefore.isText) return null;
  if (promptRichTextSchema.marks.say.isInSet(nodeBefore.marks)) return null;

  const text = nodeBefore.text ?? "";
  let i = text.length - 1;
  while (i >= 0) {
    const ch = text[i];
    if (ch === "@") {
      const prev = text[i - 1];
      if (i === 0 || !/\w/.test(prev ?? "")) {
        const rawQuery = text.slice(i + 1);
        const isWrapped = rawQuery.startsWith("[");
        if (!isWrapped && !/^[\p{L}\p{M}\p{N}_/]*$/u.test(rawQuery)) return null;
        const tokenLen = text.length - i;
        return {
          from: $from.pos - tokenLen,
          to: $from.pos,
          query: isWrapped ? rawQuery.slice(1) : rawQuery,
        };
      }
      return null;
    }
    if (ch === "]" || /\s/.test(ch)) return null;
    i -= 1;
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

  const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  icon.setAttribute("viewBox", "0 0 24 24");
  icon.setAttribute("fill", "none");
  icon.setAttribute("stroke", "currentColor");
  icon.setAttribute("stroke-width", "2");
  icon.setAttribute("stroke-linecap", "round");
  icon.setAttribute("stroke-linejoin", "round");
  icon.setAttribute("aria-hidden", "true");
  icon.setAttribute("class", "size-3 shrink-0");
  const path1 = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path1.setAttribute("d", "M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z");
  const path2 = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path2.setAttribute("d", "M19 10v2a7 7 0 0 1-14 0v-2");
  const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
  line.setAttribute("x1", "12");
  line.setAttribute("x2", "12");
  line.setAttribute("y1", "19");
  line.setAttribute("y2", "22");
  icon.append(path1, path2, line);

  const label = document.createElement("span");
  label.textContent = formatReferenceName(span.who);

  const caret = document.createElement("span");
  caret.setAttribute("aria-hidden", "true");
  caret.className = "opacity-70";
  caret.textContent = "▾";

  btn.append(icon, label, caret);
  return btn;
}

function buildEditorDecorations(
  doc: PMNode,
  lookup: MentionLookup,
  placeholder: string,
  hasAnyAssets: boolean,
): DecorationSet {
  const decorations: Decoration[] = [];
  const isEmpty =
    doc.childCount === 1 &&
    doc.firstChild !== null &&
    doc.firstChild.content.size === 0;

  if (isEmpty && placeholder) {
    decorations.push(
      Decoration.node(0, doc.firstChild.nodeSize, {
        "data-placeholder": placeholder,
        class:
          "before:pointer-events-none before:float-left before:h-0 before:text-muted-foreground before:content-[attr(data-placeholder)]",
      }),
    );
  }

  doc.descendants((node, pos) => {
    if (node.type === promptRichTextSchema.nodes.mention) {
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
      Decoration.widget(
        span.from,
        () => createSpeakerBadgeElement(span, lookup, hasAnyAssets),
        {
          side: -1,
          key: `say-badge-${span.from}-${span.to}-${span.who}-${Object.hasOwn(lookup, span.who)}`,
          stopEvent: () => true,
        },
      ),
    );
  }

  return DecorationSet.create(doc, decorations);
}

type SpeakerMenuTarget =
  | { mode: "insert"; anchor: HTMLElement }
  | { mode: "wrap"; from: number; to: number; anchor: HTMLElement }
  | { mode: "edit"; from: number; to: number; currentWho: string; anchor: HTMLElement };

export interface RichPromptEditorProps {
  value: string;
  onChange: (next: string) => void;
  lookup?: MentionLookup;
  candidates?: Partial<Record<AssetKind, MentionCandidate[]>>;
  characterOptions?: MentionCandidate[];
  enableMentions?: boolean;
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

export function RichPromptEditor({
  value,
  onChange,
  lookup = EMPTY_LOOKUP,
  candidates = EMPTY_CANDIDATES,
  characterOptions,
  enableMentions = true,
  projectName,
  placeholder = "",
  ariaLabel,
  ariaDescribedBy,
  disabled = false,
  compact = false,
  className,
}: RichPromptEditorProps) {
  const { t } = useTranslation("dashboard");
  const containerRef = useRef<HTMLDivElement>(null);
  const mountRef = useRef<HTMLDivElement>(null);
  const editorDomRef = useRef<HTMLElement | null>(null);
  const [atAnchorEl, setAtAnchorEl] = useState<HTMLSpanElement | null>(null);
  const atAnchorRef = useRef<HTMLSpanElement | null>(null);
  const insertSayBtnRef = useRef<HTMLButtonElement>(null);
  const wrapSayBtnRef = useRef<HTMLButtonElement>(null);
  const viewRef = useRef<EditorView | null>(null);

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
  const lookupRef = useRef(lookup);
  const placeholderRef = useRef(placeholder);
  const disabledRef = useRef(disabled);
  const enableMentionsRef = useRef(enableMentions);
  const ariaLabelRef = useRef(ariaLabel);

  const resolvedCharacters = useMemo(
    () => characterOptions ?? candidates.character ?? [],
    [characterOptions, candidates.character],
  );
  const hasAnyAssets = useMemo(
    () => Object.keys(lookup).length > 0 || resolvedCharacters.length > 0,
    [lookup, resolvedCharacters.length],
  );
  const hasAnyAssetsRef = useRef(hasAnyAssets);

  const [atMatch, setAtMatch] = useState<AtTriggerMatch | null>(null);
  const atMatchRef = useRef<AtTriggerMatch | null>(null);
  const [activeOptionId, setActiveOptionId] = useState<string | null>(null);
  const mentionPreviewOpenRef = useRef(false);

  useLayoutEffect(() => {
    onChangeRef.current = onChange;
    lookupRef.current = lookup;
    placeholderRef.current = placeholder;
    disabledRef.current = disabled;
    enableMentionsRef.current = enableMentions;
    ariaLabelRef.current = ariaLabel;
    hasAnyAssetsRef.current = hasAnyAssets;
    atMatchRef.current = atMatch;
  });

  const [selectionRange, setSelectionRange] = useState<{ from: number; to: number } | null>(null);
  const [speakerMenu, setSpeakerMenu] = useState<SpeakerMenuTarget | null>(null);
  const [customSpeaker, setCustomSpeaker] = useState("");

  const closeAtPicker = useCallback(() => {
    setAtMatch(null);
    setActiveOptionId(null);
  }, []);

  const positionAtAnchor = useCallback((view: EditorView, pos: number) => {
    const anchor = atAnchorRef.current;
    const container = containerRef.current;
    if (!anchor || !container) return;
    try {
      const coords = view.coordsAtPos(pos);
      const box = container.getBoundingClientRect();
      anchor.style.left = `${Math.max(8, coords.left - box.left)}px`;
      anchor.style.top = `${Math.max(8, coords.bottom - box.top)}px`;
    } catch {
      anchor.style.left = "12px";
      anchor.style.top = "36px";
    }
  }, []);

  const syncSelectionAndTrigger = useCallback(
    (view: EditorView) => {
      const { state } = view;
      if (!state.selection.empty && !(state.selection instanceof NodeSelection)) {
        const selectedText = state.doc.textBetween(state.selection.from, state.selection.to, " ");
        setSelectionRange(selectedText.trim() ? { from: state.selection.from, to: state.selection.to } : null);
      } else {
        setSelectionRange(null);
      }

      if (!enableMentionsRef.current || view.composing || disabledRef.current) {
        setAtMatch(null);
        return;
      }
      const match = detectAtTrigger(state);
      if (match) {
        positionAtAnchor(view, match.from);
        setAtMatch(match);
      } else {
        setAtMatch(null);
      }
    },
    [positionAtAnchor],
  );

  const buildPlugins = useCallback(
    () => [
      history(),
      keymap({
        "Mod-z": undo,
        "Mod-y": redo,
        "Mod-Shift-z": redo,
        Backspace: (state, dispatch) => {
          if (!state.selection.empty) {
            return deleteSelection(state, dispatch);
          }
          const { $from } = state.selection;
          if ($from.nodeBefore?.type === promptRichTextSchema.nodes.mention) {
            const pillPos = $from.pos - $from.nodeBefore.nodeSize;
            dispatch?.(state.tr.setSelection(NodeSelection.create(state.doc, pillPos)));
            return true;
          }
          return false;
        },
        Delete: (state, dispatch) => {
          if (!state.selection.empty) {
            return deleteSelection(state, dispatch);
          }
          const { $from } = state.selection;
          if ($from.nodeAfter?.type === promptRichTextSchema.nodes.mention) {
            dispatch?.(state.tr.setSelection(NodeSelection.create(state.doc, $from.pos)));
            return true;
          }
          return false;
        },
        Escape: (state, dispatch) => {
          if (atMatchRef.current) {
            closeAtPicker();
            return true;
          }
          if (state.storedMarks && state.storedMarks.length > 0) {
            dispatch?.(state.tr.setStoredMarks([]));
            return true;
          }
          return false;
        },
        ArrowRight: (state, dispatch) => {
          if (!state.selection.empty) return false;
          const { $from } = state.selection;
          const hasStoredSay = Boolean(state.storedMarks && promptRichTextSchema.marks.say.isInSet(state.storedMarks));
          if (hasStoredSay) {
            dispatch?.(state.tr.setStoredMarks([]));
            return true;
          }
          const beforeHasSay = Boolean(
            $from.nodeBefore?.isText && promptRichTextSchema.marks.say.isInSet($from.nodeBefore.marks),
          );
          const afterHasSay = Boolean(
            $from.nodeAfter?.isText && promptRichTextSchema.marks.say.isInSet($from.nodeAfter.marks),
          );
          if (beforeHasSay && !afterHasSay && state.storedMarks === null) {
            dispatch?.(state.tr.setStoredMarks([]));
            return true;
          }
          return false;
        },
      }),
      keymap(baseKeymap),
      new Plugin({
        key: DECORATION_PLUGIN_KEY,
        state: {
          init(_, state) {
            return buildEditorDecorations(
              state.doc,
              lookupRef.current,
              placeholderRef.current,
              hasAnyAssetsRef.current,
            );
          },
          apply(tr, oldSet, _oldState, newState) {
            if (tr.docChanged || tr.getMeta(DECORATION_PLUGIN_KEY)) {
              return buildEditorDecorations(
                newState.doc,
                lookupRef.current,
                placeholderRef.current,
                hasAnyAssetsRef.current,
              );
            }
            return oldSet;
          },
        },
        props: {
          decorations(state) {
            return DECORATION_PLUGIN_KEY.getState(state) as DecorationSet | undefined;
          },
        },
      }),
    ],
    [closeAtPicker],
  );

  useEffect(() => {
    const mount = mountRef.current;
    if (!mount) return;

    const initialDoc = parsePromptToDoc(lastEmittedRef.current, {
      parseMentions: enableMentionsRef.current,
    });

    const state = EditorState.create({
      schema: promptRichTextSchema,
      doc: initialDoc,
      selection: TextSelection.atEnd(initialDoc),
      plugins: buildPlugins(),
    });

    const view = new EditorView(mount, {
      state,
      editable: () => !disabledRef.current,
      attributes: {
        style: "white-space: pre-wrap;",
        role: enableMentionsRef.current ? "combobox" : "textbox",
        "aria-multiline": "true",
        "aria-label": ariaLabelRef.current,
        spellcheck: "false",
      },
      clipboardTextSerializer(slice) {
        const wrapper = promptRichTextSchema.nodes.doc.create(
          null,
          slice.content.firstChild?.type === promptRichTextSchema.nodes.paragraph
            ? slice.content
            : [promptRichTextSchema.nodes.paragraph.create(null, slice.content)],
        );
        return serializeDocToPrompt(wrapper);
      },
      handleTextInput(currentView, from, to, text) {
        const sayMark =
          promptRichTextSchema.marks.say.isInSet(currentView.state.storedMarks ?? []) ??
          (to > from ? findUniformSayMarkInRange(currentView.state.doc, from, to) : null);
        if (sayMark) {
          let tr = currentView.state.tr.insertText(text, from, to);
          tr = tr.addMark(from, from + text.length, sayMark);
          tr = tr.setStoredMarks([sayMark]);
          currentView.dispatch(tr.scrollIntoView());
          return true;
        }
        if (to > from && currentView.state.doc.rangeHasMark(from, to, promptRichTextSchema.marks.say)) {
          let tr = currentView.state.tr.insertText(text, from, to);
          tr = tr.removeMark(from, from + text.length, promptRichTextSchema.marks.say);
          tr = tr.setStoredMarks([]);
          currentView.dispatch(tr.scrollIntoView());
          return true;
        }
        return false;
      },
      handlePaste( currentView, event ) {
        const raw = event.clipboardData?.getData("text/plain");
        if (!raw) return false;
        const containsStructuredTokens =
          hasSayTag(raw) ||
          (enableMentionsRef.current && new RegExp(MENTION_RE.source).test(raw));
        if (!containsStructuredTokens) return false;
        const parsed = parsePromptToDoc(raw, { parseMentions: enableMentionsRef.current });
        const tr = currentView.state.tr.replaceSelection(new Slice(parsed.content, 1, 1));
        currentView.dispatch(tr.scrollIntoView());
        return true;
      },
      handleClickOn(currentView, _pos, node, nodePos) {
        if (node.type === promptRichTextSchema.nodes.mention) {
          currentView.dispatch(currentView.state.tr.setSelection(NodeSelection.create(currentView.state.doc, nodePos)));
          return true;
        }
        return false;
      },
      handleDOMEvents: {
        blur: () => {
          if (!mentionPreviewOpenRef.current) {
            closeAtPicker();
          }
          return false;
        },
      },
      dispatchTransaction(tr: Transaction) {
        const nextState = view.state.apply(tr);
        view.updateState(nextState);
        if (tr.docChanged && !view.composing) {
          const serialized = serializeDocToPrompt(nextState.doc);
          if (serialized !== lastEmittedRef.current) {
            recordEmission(serialized);
            onChangeRef.current(serialized);
          }
        }
        syncSelectionAndTrigger(view);
      },
    });

    viewRef.current = view;
    editorDomRef.current = view.dom;

    let pendingImeSay: {
      from: number;
      mark: ReturnType<typeof createSayMark> | null;
      beforeDoc: PMNode;
    } | null = null;

    const handleCompositionStart = () => {
      if (view.isDestroyed) return;
      const { from, to } = view.state.selection;
      const sayMark =
        promptRichTextSchema.marks.say.isInSet(view.state.storedMarks ?? []) ??
        (to > from ? findUniformSayMarkInRange(view.state.doc, from, to) : null);
      if (sayMark) {
        pendingImeSay = { from, mark: sayMark, beforeDoc: view.state.doc };
      } else if (to > from && view.state.doc.rangeHasMark(from, to, promptRichTextSchema.marks.say)) {
        pendingImeSay = { from, mark: null, beforeDoc: view.state.doc };
      } else {
        pendingImeSay = null;
      }
    };

    const handleCompositionEnd = (event: CompositionEvent) => {
      if (view.isDestroyed) return;
      if (pendingImeSay) {
        const { from, mark, beforeDoc } = pendingImeSay;
        pendingImeSay = null;
        const docChanged = !view.state.doc.eq(beforeDoc);
        const committedText = event.data ?? "";
        const end = view.state.selection.to;
        if (docChanged && committedText.length > 0) {
          if (mark) {
            if (end > from && !view.state.doc.rangeHasMark(from, end, promptRichTextSchema.marks.say)) {
              const tr = view.state.tr.addMark(from, end, mark).setStoredMarks([mark]);
              view.updateState(view.state.apply(tr));
            }
          } else if (end >= from) {
            let tr = view.state.tr;
            if (end > from) {
              tr = tr.removeMark(from, end, promptRichTextSchema.marks.say);
            }
            tr = tr.setStoredMarks([]);
            view.updateState(view.state.apply(tr));
          }
        }
      }
      const serialized = serializeDocToPrompt(view.state.doc);
      if (serialized !== lastEmittedRef.current) {
        recordEmission(serialized);
        onChangeRef.current(serialized);
      }
      syncSelectionAndTrigger(view);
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

    view.dom.addEventListener("compositionstart", handleCompositionStart);
    view.dom.addEventListener("compositionend", handleCompositionEnd);
    mount.addEventListener("click", handleBadgeClick);

    return () => {
      view.dom.removeEventListener("compositionstart", handleCompositionStart);
      view.dom.removeEventListener("compositionend", handleCompositionEnd);
      mount.removeEventListener("click", handleBadgeClick);
      view.destroy();
      viewRef.current = null;
      editorDomRef.current = null;
    };
  }, [buildPlugins, closeAtPicker, recordEmission, syncSelectionAndTrigger]);

  useEffect(() => {
    const view = viewRef.current;
    if (!view || view.isDestroyed) return;
    const dom = view.dom;
    dom.setAttribute("role", enableMentions ? "combobox" : "textbox");
    dom.setAttribute("aria-multiline", "true");
    dom.setAttribute("aria-label", ariaLabel);
    dom.setAttribute("spellcheck", "false");
    if (enableMentions) {
      dom.setAttribute("aria-expanded", String(Boolean(atMatch)));
      dom.setAttribute("aria-controls", MENTION_PICKER_DEFAULT_ID);
      dom.setAttribute("aria-autocomplete", "list");
      if (atMatch && activeOptionId) {
        dom.setAttribute("aria-activedescendant", activeOptionId);
      } else {
        dom.removeAttribute("aria-activedescendant");
      }
    } else {
      dom.removeAttribute("aria-expanded");
      dom.removeAttribute("aria-controls");
      dom.removeAttribute("aria-autocomplete");
      dom.removeAttribute("aria-activedescendant");
    }
    if (ariaDescribedBy) {
      dom.setAttribute("aria-describedby", ariaDescribedBy);
    } else {
      dom.removeAttribute("aria-describedby");
    }
    if (disabled) {
      dom.setAttribute("aria-disabled", "true");
    } else {
      dom.removeAttribute("aria-disabled");
    }
    dom.className = cn(
      "ar-prosemirror w-full px-3 py-2.5 font-sans text-sm leading-6 break-words whitespace-pre-wrap outline-none",
      "[&_.ProseMirror-selectednode]:ring-2 [&_.ProseMirror-selectednode]:ring-ring [&_.ProseMirror-selectednode]:ring-offset-1",
      compact ? "min-h-20" : "min-h-48",
      disabled && "cursor-not-allowed opacity-70",
    );
    view.setProps({ editable: () => !disabledRef.current });
  }, [activeOptionId, ariaDescribedBy, ariaLabel, atMatch, compact, disabled, enableMentions]);

  useEffect(() => {
    const view = viewRef.current;
    if (!view || view.isDestroyed) return;
    if (value === lastEmittedRef.current) {
      recentEmittedRef.current.clear();
      recentEmittedRef.current.add(value);
      return;
    }
    if (recentEmittedRef.current.has(value) || serializeDocToPrompt(view.state.doc) === value) {
      return;
    }
    lastEmittedRef.current = value;
    recentEmittedRef.current.clear();
    recentEmittedRef.current.add(value);
    const nextDoc = parsePromptToDoc(value, { parseMentions: enableMentions });
    const nextState = EditorState.create({
      schema: promptRichTextSchema,
      doc: nextDoc,
      selection: TextSelection.atEnd(nextDoc),
      plugins: buildPlugins(),
    });
    view.updateState(nextState);
    setAtMatch(null);
    setSelectionRange(null);
  }, [buildPlugins, enableMentions, value]);

  useEffect(() => {
    const view = viewRef.current;
    if (!view || view.isDestroyed) return;
    view.dispatch(view.state.tr.setMeta(DECORATION_PLUGIN_KEY, true));
  }, [lookup, placeholder, hasAnyAssets]);

  const handleMentionSelect = useCallback(
    (ref: { type: AssetKind; name: string }) => {
      const view = viewRef.current;
      const match = atMatchRef.current;
      if (!view || !match) {
        closeAtPicker();
        return;
      }
      const pill = createMentionNode(ref.name);
      const trailingSpace = promptRichTextSchema.text(" ");
      let tr = view.state.tr.replaceWith(match.from, match.to, [pill, trailingSpace]);
      const cursorPos = match.from + pill.nodeSize + trailingSpace.nodeSize;
      tr = tr.setSelection(TextSelection.create(tr.doc, cursorPos)).setStoredMarks([]);
      view.dispatch(tr.scrollIntoView());
      view.focus();
      closeAtPicker();
    },
    [closeAtPicker],
  );

  const insertSayAtRange = useCallback(
    (who: string, replaceFrom: number, replaceTo: number) => {
      const view = viewRef.current;
      const normalizedWho = normalizeAssetName(who);
      if (!view || !normalizedWho) return;
      const sample = t("rich_prompt_say_sample");
      const mark = createSayMark(normalizedWho);
      const sayNode = promptRichTextSchema.text(sample, [mark]);
      let tr = view.state.tr.replaceWith(replaceFrom, replaceTo, sayNode);
      tr = tr.setSelection(TextSelection.create(tr.doc, replaceFrom, replaceFrom + sayNode.nodeSize));
      tr = tr.setStoredMarks([mark]);
      view.dispatch(tr.scrollIntoView());
      view.focus();
    },
    [t],
  );

  const handleMentionSelectSpeech = useCallback(
    (characterName: string) => {
      const match = atMatchRef.current;
      closeAtPicker();
      if (!match) return;
      insertSayAtRange(characterName, match.from, match.to);
    },
    [closeAtPicker, insertSayAtRange],
  );

  const applySpeakerChoice = useCallback(
    (rawWho: string) => {
      const who = normalizeAssetName(rawWho);
      const view = viewRef.current;
      const target = speakerMenu;
      if (!view || !target || !who) return;
      const mark = createSayMark(who);

      if (target.mode === "edit" || target.mode === "wrap") {
        const maxPos = view.state.doc.content.size;
        const from = Math.max(0, Math.min(target.from, maxPos));
        const to = Math.max(from, Math.min(target.to, maxPos));
        if (to > from) {
          let tr = view.state.tr.removeMark(from, to, promptRichTextSchema.marks.say);
          tr = tr.addMark(from, to, mark);
          tr = tr.setSelection(TextSelection.create(tr.doc, to)).setStoredMarks([]);
          view.dispatch(tr.scrollIntoView());
        }
        view.focus();
      } else {
        const { from, to } = view.state.selection;
        if (to > from && !(view.state.selection instanceof NodeSelection)) {
          let tr = view.state.tr.removeMark(from, to, promptRichTextSchema.marks.say);
          tr = tr.addMark(from, to, mark);
          tr = tr.setSelection(TextSelection.create(tr.doc, to)).setStoredMarks([]);
          view.dispatch(tr.scrollIntoView());
          view.focus();
        } else {
          insertSayAtRange(who, from, to);
        }
      }
      setSpeakerMenu(null);
      setCustomSpeaker("");
    },
    [insertSayAtRange, speakerMenu],
  );

  const unwrapSaySpan = useCallback(() => {
    const view = viewRef.current;
    if (!view || !speakerMenu || speakerMenu.mode !== "edit") return;
    const maxPos = view.state.doc.content.size;
    const from = Math.max(0, Math.min(speakerMenu.from, maxPos));
    const to = Math.max(from, Math.min(speakerMenu.to, maxPos));
    if (to > from) {
      const tr = view.state.tr
        .removeMark(from, to, promptRichTextSchema.marks.say)
        .setStoredMarks([]);
      view.dispatch(tr);
    }
    setSpeakerMenu(null);
    setCustomSpeaker("");
    view.focus();
  }, [speakerMenu]);

  const handleInsertMentionTrigger = useCallback(() => {
    const view = viewRef.current;
    if (!view || disabledRef.current) return;
    const { from, to } = view.state.selection;
    const needLeadingSpace =
      from === to &&
      (() => {
        const $pos = view.state.doc.resolve(from);
        const prevChar = $pos.nodeBefore?.isText ? ($pos.nodeBefore.text ?? "").slice(-1) : "";
        return Boolean(prevChar && /\w/.test(prevChar));
      })();
    const insertText = needLeadingSpace ? " @" : "@";
    const tr = view.state.tr.insertText(insertText, from, to).setStoredMarks([]);
    view.dispatch(tr.scrollIntoView());
    view.focus();
  }, []);

  const handleMentionPreviewOpenChange = useCallback((isOpen: boolean) => {
    if (isOpen) {
      mentionPreviewOpenRef.current = true;
      return;
    }
    viewRef.current?.focus();
    queueMicrotask(() => {
      viewRef.current?.focus();
      mentionPreviewOpenRef.current = false;
    });
  }, []);

  return (
    <div
      ref={containerRef}
      className={cn(
        "relative flex flex-col rounded-xl border border-input bg-muted/50 transition-colors duration-fast focus-within:border-ring focus-within:ring-3 focus-within:ring-ring/50",
        className,
      )}
    >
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
        {selectionRange ? (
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
        )}
        <span className="ml-auto hidden truncate text-[11px] text-muted-foreground/80 sm:inline">
          {t(enableMentions ? "rich_prompt_toolbar_hint_ref" : "rich_prompt_toolbar_hint_sb")}
        </span>
      </div>

      <div ref={mountRef} className="relative flex-1" />

      <span
        ref={(el) => {
          atAnchorRef.current = el;
          setAtAnchorEl(el);
        }}
        aria-hidden="true"
        className="pointer-events-none absolute h-0 w-0"
      />

      {enableMentions && atMatch && (
        <MentionPicker
          open
          query={atMatch.query}
          candidates={candidates}
          projectName={projectName}
          anchorElement={atAnchorEl}
          returnFocusRef={editorDomRef}
          onPreviewOpenChange={handleMentionPreviewOpenChange}
          onSelect={handleMentionSelect}
          onSelectSpeech={handleMentionSelectSpeech}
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
