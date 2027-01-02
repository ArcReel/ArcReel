import { Fragment, memo, type ReactNode, useCallback, useDeferredValue, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { ChevronDown, ChevronUp, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { Paragraph } from "./manuscript";
import { useVirtualList } from "./useVirtualList";

// DOM selections may include paragraph numbers, shot links and search marks.
// Map both endpoints back to the original string, preserving blank lines and CRLF.
function offsetInPaper(root: HTMLElement, node: Node, offset: number) {
  const text = (node instanceof Element ? node : node.parentElement)?.closest<HTMLElement>("[data-offset]");
  if (!text || !root.contains(text)) return null;
  const range = document.createRange();
  range.selectNodeContents(text);
  range.setEnd(node, offset);
  return Number(text.dataset.offset) + range.toString().length;
}

// Keep the text nodes intact while dragging a selection. Search highlights can split
// a paragraph across several text nodes, so locate the caret in the rendered text.
function CutMarker({ position, query }: { position: number; query: string }) {
  const ref = useRef<HTMLSpanElement>(null);
  useLayoutEffect(() => {
    const marker = ref.current!;
    const paragraph = marker.parentElement!;
    const walker = document.createTreeWalker(paragraph.querySelector("[data-offset]")!, NodeFilter.SHOW_TEXT);
    let remaining = position;
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const length = node.textContent?.length ?? 0;
      if (remaining > length) {
        remaining -= length;
        continue;
      }
      const range = document.createRange();
      range.setStart(node, remaining);
      range.collapse(true);
      const place = () => {
        const rect = range.getBoundingClientRect();
        const parent = paragraph.getBoundingClientRect();
        marker.style.left = `${rect.left - parent.left}px`;
        marker.style.top = `${rect.top - parent.top}px`;
        marker.style.height = `${rect.height}px`;
      };
      place();
      if (typeof ResizeObserver === "undefined") return;
      const observer = new ResizeObserver(place);
      observer.observe(paragraph);
      return () => observer.disconnect();
    }
  }, [position, query]);
  return <span ref={ref} aria-hidden className="pointer-events-none absolute w-0.5 rounded-full bg-primary before:absolute before:-top-1 before:-left-0.5 before:size-1.5 before:rounded-full before:bg-primary" />;
}

function findCutParagraph(paragraphs: Paragraph[], cutEnd: number | undefined): number {
  if (cutEnd === undefined || cutEnd <= 0 || !paragraphs.length) return -1;
  let lo = 0;
  let hi = paragraphs.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >>> 1;
    const p = paragraphs[mid];
    if (cutEnd < p.offset) hi = mid - 1;
    else if (cutEnd > p.offset + p.text.length) lo = mid + 1;
    else return mid;
  }
  return -1;
}

export const SourcePaperReader = memo(function SourcePaperReader({ text, paragraphs, onSelect, focusShot, passage, tools, searchTarget, cutEnd, visible = true }: {
  text: string; paragraphs: Paragraph[]; onSelect?: (selection: string, end: number) => void;
  searchTarget?: HTMLElement | null; cutEnd?: number; visible?: boolean;
  tools?: ReactNode; focusShot?: (id: string) => void; passage?: { index: number };
}) {
  const { t } = useTranslation("dashboard");
  const search = useRef<HTMLInputElement>(null);
  const root = useRef<HTMLElement>(null);
  const [rootEl, setRootEl] = useState<HTMLElement | null>(null);
  const bindRoot = useCallback((el: HTMLElement | null) => {
    root.current = el;
    setRootEl(el);
  }, []);
  const [query, setQuery] = useState("");
  const deferredQuery = useDeferredValue(query);
  const [index, setIndex] = useState(0);

  const searchIndex = useMemo(() => {
    if (!deferredQuery) {
      return { count: 0, starts: null as Int32Array | null, matchParagraphs: null as number[] | null };
    }
    const starts = new Int32Array(paragraphs.length);
    const matchParagraphs: number[] = [];
    let count = 0;
    const qLen = deferredQuery.length;
    for (let i = 0; i < paragraphs.length; i++) {
      starts[i] = count;
      const line = paragraphs[i].text;
      let pos = line.indexOf(deferredQuery);
      while (pos !== -1) {
        matchParagraphs.push(i);
        count++;
        pos = line.indexOf(deferredQuery, pos + qLen);
      }
    }
    return { count, starts, matchParagraphs };
  }, [paragraphs, deferredQuery]);

  const { count } = searchIndex;
  const current = count ? index % count : 0;
  const move = (delta: number) => setIndex((current + delta + count) % count);
  const currentMatchParagraph = searchIndex.matchParagraphs?.[current];
  const cutParagraph = useMemo(() => findCutParagraph(paragraphs, cutEnd), [paragraphs, cutEnd]);

  const pinnedIndices = useMemo(() => {
    const pinned: number[] = [];
    if (passage !== undefined) pinned.push(passage.index);
    if (currentMatchParagraph !== undefined) pinned.push(currentMatchParagraph);
    if (cutParagraph >= 0) pinned.push(cutParagraph);
    return pinned;
  }, [passage, currentMatchParagraph, cutParagraph]);

  const getParagraphKey = useCallback((i: number) => String(paragraphs[i].offset), [paragraphs]);
  const virtual = useVirtualList({
    count: paragraphs.length,
    getKey: getParagraphKey,
    estimateHeight: 78,
    overscanPx: 600,
    threshold: 40,
    includeMargin: true,
    listElement: rootEl,
    pinnedIndices,
    visible,
  });

  useEffect(() => {
    root.current?.querySelector("mark[aria-current]")?.scrollIntoView({ block: "center" });
  }, [deferredQuery, current, count]);
  useEffect(() => {
    if (!passage) return;
    const para = root.current?.querySelector<HTMLElement>(`[data-par="${passage.index}"]`);
    para?.scrollIntoView({ block: "center" });
    para?.focus({ preventScroll: true });
  }, [passage]);
  useEffect(() => {
    if (!onSelect) return;
    const capture = () => {
      const selection = window.getSelection();
      if (!root.current || !selection?.rangeCount) return;
      const range = selection.getRangeAt(0);
      if (!root.current.contains(range.startContainer)) return;
      const start = offsetInPaper(root.current, range.startContainer, range.startOffset);
      const end = offsetInPaper(root.current, range.endContainer, range.endOffset);
      if (start !== null && end !== null) onSelect(text.slice(start, end), end);
      else onSelect("", 0);
    };
    document.addEventListener("selectionchange", capture);
    return () => document.removeEventListener("selectionchange", capture);
  }, [text, onSelect]);
  const searchBar = <div className={searchTarget
      ? "flex h-8 min-w-0 max-md:h-11 items-center gap-1 rounded-lg bg-muted px-2 focus-within:ring-2 focus-within:ring-ring"
      : "glass-surface sticky top-2 z-10 mx-auto flex h-10 max-md:h-11 w-full max-w-md items-center gap-1 rounded-xl px-2 focus-within:ring-2 focus-within:ring-ring"}>
      <Search className="size-4 shrink-0 text-muted-foreground"/>
      <input ref={search} type="search" className="min-w-0 flex-1 bg-transparent text-sm max-md:text-base outline-none placeholder:text-muted-foreground" placeholder={t("source_find")} aria-label={t("source_find")}
        value={query} onChange={e => { setQuery(e.target.value); setIndex(0); }}
        onKeyDown={e => { if (count && e.key === "Enter") move(e.shiftKey ? -1 : 1); }}/>
      {query && <><output className="shrink-0 text-xs tabular-nums">{`${count ? current + 1 : 0} / ${count}`}</output>
      <Button size="icon-xs" variant="ghost" className="max-md:size-10" aria-label={t("source_previous")} disabled={!count} onClick={() => move(-1)}><ChevronUp /></Button>
      <Button size="icon-xs" variant="ghost" className="max-md:size-10" aria-label={t("source_next")} disabled={!count} onClick={() => move(1)}><ChevronDown /></Button></>}
      {tools}
    </div>;
  return <div className="flex-1" onKeyDownCapture={event => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "f") {
      event.preventDefault();
      search.current?.focus();
      search.current?.select();
    }
  }}>
    {searchTarget === undefined ? searchBar : searchTarget && createPortal(searchBar, searchTarget)}
    <article className={cutEnd === undefined ? "paper" : "paper project-paper"} ref={bindRoot}>
      {virtual.segments.map((seg) => {
        if (seg.type === "spacer") {
          return <div key={seg.key} style={{ height: seg.height }} aria-hidden />;
        }
        const i = seg.index;
        const { shots, offset, text: line } = paragraphs[i];
        const parts = deferredQuery ? line.split(deferredQuery) : null;
        const start = searchIndex.starts ? searchIndex.starts[i] : 0;
        const key = String(offset);
        return (
          <p key={offset} ref={virtual.virtualized ? virtual.getItemRef(key) : undefined} data-par={i} tabIndex={-1}>
            <small>{String(i + 1).padStart(2, "0")}</small>
            <span data-offset={offset}>
              {parts ? parts.map((part, j) => (
                <Fragment key={j}>
                  {j > 0 && <mark aria-current={start + j - 1 === current || undefined}>{deferredQuery}</mark>}
                  {part}
                </Fragment>
              )) : line}
            </span>
            {cutEnd !== undefined && cutEnd > 0 && cutEnd >= offset && cutEnd <= offset + line.length &&
              <CutMarker position={cutEnd - offset} query={deferredQuery} />}
            {shots.map(id => <button key={id} className="sb-chip ml-2" onClick={() => focusShot?.(id)}>{id}</button>)}
          </p>
        );
      })}
    </article>
  </div>;
});
