"""Small per-query BM25 index over the current memory snapshot."""

import math
import re
import unicodedata
from collections import Counter
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lib.agent.memory_facts import ScopedFact

_CJK = r"\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af\u3040-\u30ff\uac00-\ud7af"
_WORD = rf"[^\W_{_CJK}]+"
_TOKEN = re.compile(rf"([{_CJK}]+)|{_WORD}(?:[-:]{_WORD})*")
_PART_SPLIT = re.compile(r"[-:]")


def _normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _tokens(text: str, singles: set[str] | None = None, *, compound_widths: set[int] | None = None):
    for match in _TOKEN.finditer(text):
        run = match[1]
        if not run or len(run) == 1:
            token = match[0]
            yield token
            if compound_widths is not None and not run and ("-" in token or ":" in token):
                # Only expand widths present in the query, keeping separators and whole word boundaries.
                boundaries = [-1, *(m.start() for m in _PART_SPLIT.finditer(token)), len(token)]
                seen = {token}
                for width in compound_widths:
                    for i in range(len(boundaries) - width):
                        part = token[boundaries[i] + 1 : boundaries[i + width]]
                        if part not in seen:
                            seen.add(part)
                            yield part
        else:
            for i in range(len(run) - 1):
                yield run[i : i + 2]
            if singles:
                yield from (ch for ch in run if ch in singles)


def _bm25(tf: int, length: int, average: float) -> float:
    k1, b = 1.2, 0.75
    return tf * (k1 + 1) / (tf + k1 * (1 - b + b * length / average)) if tf else 0.0


def search_facts(facts: list[ScopedFact], query: str = "") -> list[ScopedFact]:
    phrase = _normalize(query)
    recent = sorted(facts, key=lambda f: (-f.updated_at.timestamp(), f.id))
    if not phrase or not recent:
        return recent
    terms = dict.fromkeys(_tokens(phrase))
    if not terms:
        return []
    singles = {term for term in terms if len(term) == 1}
    widths = {1 + term.count("-") + term.count(":") for term in terms}
    fields = [(_normalize(f.text), _normalize(f.why or "")) for f in recent]
    docs = [
        (
            Counter(_tokens(text, singles, compound_widths=widths)),
            Counter(_tokens(why, singles, compound_widths=widths)),
        )
        for text, why in fields
    ]
    n = len(docs)
    avg_text = sum(text.total() for text, _ in docs) / n
    avg_why = sum(why.total() for _, why in docs) / n
    df = Counter(term for text, why in docs for term in text.keys() | why.keys())
    scores: dict[int, float] = {}
    for i, (text, why) in enumerate(docs):
        matched = [t for t in terms if t in text or t in why]
        if not matched:
            continue
        length, reason_length = text.total(), why.total()
        score = sum(
            math.log1p((n - df[t] + 0.5) / (df[t] + 0.5))
            * (_bm25(text[t], length, avg_text) + 0.4 * _bm25(why[t], reason_length, avg_why))
            for t in matched
        )
        exact = 1.0 if phrase in fields[i][0] else 0.4 if phrase in fields[i][1] else 0.0
        scores[i] = score * (1 + len(matched) / len(terms) + exact)
    # Stable sort retains recency and ID for ties within a scope.
    return [recent[i] for i in sorted(scores, key=lambda i: (-scores[i], recent[i].scope != "project"))]
