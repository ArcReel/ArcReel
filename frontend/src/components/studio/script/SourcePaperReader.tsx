import { type ReactNode, Fragment, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ChevronDown, ChevronUp, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { Paragraph } from "./manuscript";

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

export function SourcePaperReader({ text, paragraphs, onSelect, focusShot, passage, tools }: {
  text: string; paragraphs: Paragraph[]; onSelect: (selection: string, end: number) => void;
  tools?: ReactNode; focusShot?: (id: string) => void; passage?: { index: number };
}) {
  const { t } = useTranslation("dashboard");
  const search = useRef<HTMLInputElement>(null);
  const root = useRef<HTMLElement>(null);
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const { rows, count } = useMemo(() => {
    let count = 0;
    const rows = [];
    for (const p of paragraphs) {
      const parts = query ? p.text.split(query) : [p.text];
      const start = count;
      count += parts.length - 1;
      rows.push({ ...p, parts, start });
    }
    return { rows, count };
  }, [paragraphs, query]);
  const current = count ? index % count : 0;
  const move = (delta: number) => setIndex((current + delta + count) % count);
  useEffect(() => {
    root.current?.querySelector("mark[aria-current]")?.scrollIntoView({ block: "center" });
  }, [query, current, count]);
  useEffect(() => {
    if (!passage) return;
    const para = root.current?.querySelector<HTMLElement>(`[data-par="${passage.index}"]`);
    para?.scrollIntoView({ block: "center" });
    para?.focus({ preventScroll: true });
  }, [passage]);
  useEffect(() => {
    function capture() {
      const selection = window.getSelection();
      if (!root.current || !selection?.rangeCount) return;
      const range = selection.getRangeAt(0);
      if (!root.current.contains(range.startContainer)) return;
      const start = offsetInPaper(root.current, range.startContainer, range.startOffset);
      const end = offsetInPaper(root.current, range.endContainer, range.endOffset);
      if (start !== null && end !== null) onSelect(text.slice(start, end), end);
      else onSelect("", 0);
    }
    document.addEventListener("selectionchange", capture);
    return () => document.removeEventListener("selectionchange", capture);
  }, [text, onSelect]);
  return <div onKeyDownCapture={event => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "f") {
      event.preventDefault();
      search.current?.focus();
      search.current?.select();
    }
  }}>
    <div className="glass-surface sticky top-0 z-10 flex h-10 items-center gap-1 rounded-xl px-2">
      <Search className="size-4 text-muted-foreground"/>
      <input ref={search} type="search" className="min-w-0 flex-1 text-sm" placeholder={t("source_find")} aria-label={t("source_find")}
        value={query} onChange={e => { setQuery(e.target.value); setIndex(0); }}
        onKeyDown={e => { if (count && e.key === "Enter") move(e.shiftKey ? -1 : 1); }}/>
      {query && <><output className="text-xs tabular-nums">{query && `${count ? current + 1 : 0} / ${count}`}</output>
      <Button size="icon-xs" variant="ghost" aria-label={t("source_previous")} disabled={!count} onClick={() => move(-1)}><ChevronUp /></Button>
      <Button size="icon-xs" variant="ghost" aria-label={t("source_next")} disabled={!count} onClick={() => move(1)}><ChevronDown /></Button></>}
      {tools}
    </div>
    <article className="paper" ref={root}>
      {rows.map(({ parts, start, shots, offset }, i) => <p key={offset} data-par={i} tabIndex={-1}>
        <small>{String(i + 1).padStart(2, "0")}</small>
        <span data-offset={offset}>{parts.map((part, j) => <Fragment key={j}>
          {j > 0 && <mark aria-current={start + j - 1 === current || undefined}>{query}</mark>}{part}
        </Fragment>)}</span>
        {shots.map(id => <button key={id} className="sb-chip ml-2" onClick={() => focusShot?.(id)}>{id}</button>)}
      </p>)}
    </article>
  </div>;
}
