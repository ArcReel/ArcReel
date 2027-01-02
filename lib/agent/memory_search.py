"""Cached read-side BM25 inverted index over the current memory snapshot."""

import math
import re
import threading
import unicodedata
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lib.agent.memory_facts import ScopedFact

_CJK = r"\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af\u3040-\u30ff\uac00-\ud7af"
_CJK_CHAR = re.compile(rf"[{_CJK}]")
_WORD = rf"[^\W_{_CJK}]+"
_TOKEN = re.compile(rf"([{_CJK}]+)|{_WORD}(?:[-:]{_WORD})*")
_PART_SPLIT = re.compile(r"[-:]")

_INDEX_CACHE_MAXSIZE = 16
_BM25_K1 = 1.2
_BM25_B = 0.75
_BM25_K1_P1 = _BM25_K1 + 1.0
_BM25_ONE_MINUS_B = 1.0 - _BM25_B

type _Postings = dict[str, dict[int, int]]
type _ContentKey = tuple[tuple[str, float, str, str, str | None], ...]
type _FastKey = tuple[int, int, int]

_cache_lock = threading.Lock()
_fact_mutation_epoch = 0


def bump_fact_mutation_epoch() -> None:
    """Invalidate identity-based search caches when a ScopedFact is mutated in place."""
    global _fact_mutation_epoch
    _fact_mutation_epoch += 1


def fact_mutation_epoch() -> int:
    return _fact_mutation_epoch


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
    return tf * _BM25_K1_P1 / (tf + _BM25_K1 * (_BM25_ONE_MINUS_B + _BM25_B * length / average)) if tf else 0.0


@dataclass(slots=True)
class _WidthExpansion:
    text_postings: _Postings
    why_postings: _Postings
    text_doc_lens: dict[int, int]
    why_doc_lens: dict[int, int]
    text_total: int
    why_total: int


@dataclass(slots=True)
class _CjkSinglesIndex:
    text_postings: _Postings
    why_postings: _Postings
    text_totals: dict[str, int]
    why_totals: dict[str, int]


def _index_field(
    doc_id: int,
    text: str,
    base_postings: _Postings,
    compounds_by_sep: dict[int, list[tuple[int, str, int]]],
    cjk_runs: list[tuple[int, str]],
) -> int:
    tokens: list[str] = []
    compounds: list[str] | None = None
    for match in _TOKEN.finditer(text):
        run = match[1]
        if not run:
            token = match[0]
            tokens.append(token)
            if "-" in token or ":" in token:
                if compounds is None:
                    compounds = [token]
                else:
                    compounds.append(token)
        elif len(run) == 1:
            tokens.append(run)
        else:
            cjk_runs.append((doc_id, run))
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))

    if not tokens:
        return 0
    for term, count in Counter(tokens).items():
        posting = base_postings.get(term)
        if posting is None:
            base_postings[term] = {doc_id: count}
        else:
            posting[doc_id] = count
    if compounds is not None:
        for token, count in Counter(compounds).items():
            sep_count = token.count("-") + token.count(":")
            compounds_by_sep.setdefault(sep_count, []).append((doc_id, token, count))
    return len(tokens)


def _build_cjk_field_singles(runs: list[tuple[int, str]]) -> tuple[_Postings, dict[str, int]]:
    postings: _Postings = {}
    totals: dict[str, int] = {}
    for doc_id, run in runs:
        for ch, count in Counter(run).items():
            p = postings.get(ch)
            if p is None:
                postings[ch] = {doc_id: count}
            else:
                p[doc_id] = p.get(doc_id, 0) + count
            totals[ch] = totals.get(ch, 0) + count
    return postings, totals


def _expand_field_compounds(
    compounds_by_sep: dict[int, list[tuple[int, str, int]]],
    width: int,
) -> tuple[_Postings, dict[int, int], int]:
    postings: _Postings = {}
    doc_lens: dict[int, int] = {}
    total = 0
    for sep_count, items in compounds_by_sep.items():
        if sep_count < width:
            continue
        for doc_id, token, count in items:
            boundaries = [-1, *(m.start() for m in _PART_SPLIT.finditer(token)), len(token)]
            seen = {token}
            added = 0
            for i in range(len(boundaries) - width):
                part = token[boundaries[i] + 1 : boundaries[i + width]]
                if part not in seen:
                    seen.add(part)
                    added += 1
                    p = postings.get(part)
                    if p is None:
                        postings[part] = {doc_id: count}
                    else:
                        p[doc_id] = p.get(doc_id, 0) + count
            if added:
                inc = added * count
                doc_lens[doc_id] = doc_lens.get(doc_id, 0) + inc
                total += inc
    return postings, doc_lens, total


def _merge_postings(base: dict[int, int] | None, extra: dict[int, int] | None) -> dict[int, int] | None:
    if not extra:
        return base
    if not base:
        return extra
    merged = base.copy()
    for doc_id, count in extra.items():
        merged[doc_id] = merged.get(doc_id, 0) + count
    return merged


@dataclass(slots=True)
class _BM25Index:
    n: int
    norm_texts: list[str]
    norm_whys: list[str]
    is_project: list[bool]
    base_text_lens: list[int]
    base_why_lens: list[int]
    total_base_text_len: int
    total_base_why_len: int
    base_text_postings: _Postings
    base_why_postings: _Postings
    cjk_text_runs: list[tuple[int, str]]
    cjk_why_runs: list[tuple[int, str]]
    compounds_text_by_sep: dict[int, list[tuple[int, str, int]]]
    compounds_why_by_sep: dict[int, list[tuple[int, str, int]]]
    _base_df_cache: dict[str, int] = field(default_factory=dict)
    _cjk_singles: _CjkSinglesIndex | None = None
    _width_cache: dict[int, _WidthExpansion] = field(default_factory=dict)
    _lazy_lock: threading.Lock = field(default_factory=threading.Lock)

    @classmethod
    def build(cls, recent: list[ScopedFact]) -> _BM25Index:
        n = len(recent)
        norm_texts: list[str] = []
        norm_whys: list[str] = []
        is_project: list[bool] = []
        base_text_lens: list[int] = []
        base_why_lens: list[int] = []
        total_base_text_len = 0
        total_base_why_len = 0
        base_text_postings: _Postings = {}
        base_why_postings: _Postings = {}
        cjk_text_runs: list[tuple[int, str]] = []
        cjk_why_runs: list[tuple[int, str]] = []
        compounds_text_by_sep: dict[int, list[tuple[int, str, int]]] = {}
        compounds_why_by_sep: dict[int, list[tuple[int, str, int]]] = {}

        for doc_id, fact in enumerate(recent):
            nt = _normalize(fact.text)
            nw = _normalize(fact.why or "")
            norm_texts.append(nt)
            norm_whys.append(nw)
            is_project.append(fact.scope == "project")
            t_len = _index_field(doc_id, nt, base_text_postings, compounds_text_by_sep, cjk_text_runs)
            w_len = _index_field(doc_id, nw, base_why_postings, compounds_why_by_sep, cjk_why_runs)
            base_text_lens.append(t_len)
            base_why_lens.append(w_len)
            total_base_text_len += t_len
            total_base_why_len += w_len

        return cls(
            n=n,
            norm_texts=norm_texts,
            norm_whys=norm_whys,
            is_project=is_project,
            base_text_lens=base_text_lens,
            base_why_lens=base_why_lens,
            total_base_text_len=total_base_text_len,
            total_base_why_len=total_base_why_len,
            base_text_postings=base_text_postings,
            base_why_postings=base_why_postings,
            cjk_text_runs=cjk_text_runs,
            cjk_why_runs=cjk_why_runs,
            compounds_text_by_sep=compounds_text_by_sep,
            compounds_why_by_sep=compounds_why_by_sep,
        )

    def _get_cjk_singles(self) -> _CjkSinglesIndex:
        cached = self._cjk_singles
        if cached is not None:
            return cached
        with self._lazy_lock:
            cached = self._cjk_singles
            if cached is not None:
                return cached
            tp, tt = _build_cjk_field_singles(self.cjk_text_runs)
            wp, wt = _build_cjk_field_singles(self.cjk_why_runs)
            cached = _CjkSinglesIndex(tp, wp, tt, wt)
            self._cjk_singles = cached
            return cached

    def _width_expansion(self, width: int) -> _WidthExpansion:
        cached = self._width_cache.get(width)
        if cached is not None:
            return cached
        with self._lazy_lock:
            cached = self._width_cache.get(width)
            if cached is not None:
                return cached
            tp, tdl, tt = _expand_field_compounds(self.compounds_text_by_sep, width)
            wp, wdl, wt = _expand_field_compounds(self.compounds_why_by_sep, width)
            exp = _WidthExpansion(tp, wp, tdl, wdl, tt, wt)
            self._width_cache[width] = exp
            return exp

    def _base_df(self, term: str, text_p: dict[int, int] | None, why_p: dict[int, int] | None) -> int:
        cached = self._base_df_cache.get(term)
        if cached is not None:
            return cached
        if text_p and why_p:
            df_t = len(text_p) + sum(1 for d in why_p if d not in text_p)
        elif text_p:
            df_t = len(text_p)
        elif why_p:
            df_t = len(why_p)
        else:
            df_t = 0
        self._base_df_cache[term] = df_t
        return df_t

    def rank(self, phrase: str, terms: dict[str, None]) -> list[int]:
        n = self.n
        cjk_singles_query = [term for term in terms if len(term) == 1 and _CJK_CHAR.fullmatch(term)]
        widths = {1 + term.count("-") + term.count(":") for term in terms}

        extra_text_total = 0
        extra_why_total = 0
        extra_text_lens: list[dict[int, int]] = []
        extra_why_lens: list[dict[int, int]] = []

        cjk_idx: _CjkSinglesIndex | None = None
        if cjk_singles_query and (self.cjk_text_runs or self.cjk_why_runs):
            cjk_idx = self._get_cjk_singles()
            for ch in cjk_singles_query:
                if ch in cjk_idx.text_postings:
                    extra_text_total += cjk_idx.text_totals[ch]
                    extra_text_lens.append(cjk_idx.text_postings[ch])
                if ch in cjk_idx.why_postings:
                    extra_why_total += cjk_idx.why_totals[ch]
                    extra_why_lens.append(cjk_idx.why_postings[ch])

        width_exps: dict[int, _WidthExpansion] = {}
        if self.compounds_text_by_sep or self.compounds_why_by_sep:
            for width in widths:
                exp = self._width_expansion(width)
                width_exps[width] = exp
                if exp.text_total:
                    extra_text_total += exp.text_total
                    extra_text_lens.append(exp.text_doc_lens)
                if exp.why_total:
                    extra_why_total += exp.why_total
                    extra_why_lens.append(exp.why_doc_lens)

        avg_text = (self.total_base_text_len + extra_text_total) / n
        avg_why = (self.total_base_why_len + extra_why_total) / n

        scores: dict[int, float] = {}
        match_counts: dict[int, int] = {}
        scores_get = scores.get
        counts_get = match_counts.get

        base_text_lens = self.base_text_lens
        base_why_lens = self.base_why_lens
        num_extra_t = len(extra_text_lens)
        num_extra_w = len(extra_why_lens)
        single_et = extra_text_lens[0] if num_extra_t == 1 else None
        single_ew = extra_why_lens[0] if num_extra_w == 1 else None
        k1 = _BM25_K1
        k1_p1 = _BM25_K1_P1
        one_minus_b = _BM25_ONE_MINUS_B
        b = _BM25_B

        for term in terms:
            base_t = self.base_text_postings.get(term)
            base_w = self.base_why_postings.get(term)

            extra_t: dict[int, int] | None = None
            extra_w: dict[int, int] | None = None
            if (
                cjk_idx is not None
                and len(term) == 1
                and (term in cjk_idx.text_postings or term in cjk_idx.why_postings)
            ):
                extra_t = cjk_idx.text_postings.get(term)
                extra_w = cjk_idx.why_postings.get(term)
            elif width_exps:
                w = 1 + term.count("-") + term.count(":")
                exp = width_exps[w]
                extra_t = exp.text_postings.get(term)
                extra_w = exp.why_postings.get(term)

            if extra_t is None and extra_w is None:
                text_p = base_t
                why_p = base_w
                df_t = self._base_df(term, text_p, why_p)
            else:
                text_p = _merge_postings(base_t, extra_t)
                why_p = _merge_postings(base_w, extra_w)
                if text_p and why_p:
                    df_t = len(text_p) + sum(1 for d in why_p if d not in text_p)
                elif text_p:
                    df_t = len(text_p)
                elif why_p:
                    df_t = len(why_p)
                else:
                    df_t = 0

            if not df_t:
                continue

            idf = math.log1p((n - df_t + 0.5) / (df_t + 0.5))

            if text_p:
                why_get = why_p.get if why_p else None
                if num_extra_t == 0 and num_extra_w == 0:
                    for doc_id, tf_t in text_p.items():
                        bm = tf_t * k1_p1 / (tf_t + k1 * (one_minus_b + b * base_text_lens[doc_id] / avg_text))
                        if why_get is not None:
                            tf_w = why_get(doc_id, 0)
                            if tf_w:
                                bm += 0.4 * (
                                    tf_w * k1_p1 / (tf_w + k1 * (one_minus_b + b * base_why_lens[doc_id] / avg_why))
                                )
                        scores[doc_id] = scores_get(doc_id, 0.0) + idf * bm
                        match_counts[doc_id] = counts_get(doc_id, 0) + 1
                else:
                    for doc_id, tf_t in text_p.items():
                        if num_extra_t == 0:
                            length = base_text_lens[doc_id]
                        elif single_et is not None:
                            length = base_text_lens[doc_id] + single_et.get(doc_id, 0)
                        else:
                            length = base_text_lens[doc_id] + sum(d.get(doc_id, 0) for d in extra_text_lens)
                        bm = tf_t * k1_p1 / (tf_t + k1 * (one_minus_b + b * length / avg_text))
                        if why_get is not None:
                            tf_w = why_get(doc_id, 0)
                            if tf_w:
                                if num_extra_w == 0:
                                    r_len = base_why_lens[doc_id]
                                elif single_ew is not None:
                                    r_len = base_why_lens[doc_id] + single_ew.get(doc_id, 0)
                                else:
                                    r_len = base_why_lens[doc_id] + sum(d.get(doc_id, 0) for d in extra_why_lens)
                                bm += 0.4 * (tf_w * k1_p1 / (tf_w + k1 * (one_minus_b + b * r_len / avg_why)))
                        scores[doc_id] = scores_get(doc_id, 0.0) + idf * bm
                        match_counts[doc_id] = counts_get(doc_id, 0) + 1

            if why_p:
                for doc_id, tf_w in why_p.items():
                    if text_p and doc_id in text_p:
                        continue
                    if num_extra_w == 0:
                        r_len = base_why_lens[doc_id]
                    elif single_ew is not None:
                        r_len = base_why_lens[doc_id] + single_ew.get(doc_id, 0)
                    else:
                        r_len = base_why_lens[doc_id] + sum(d.get(doc_id, 0) for d in extra_why_lens)
                    bm_w = tf_w * k1_p1 / (tf_w + k1 * (one_minus_b + b * r_len / avg_why))
                    scores[doc_id] = scores_get(doc_id, 0.0) + idf * (0.4 * bm_w)
                    match_counts[doc_id] = counts_get(doc_id, 0) + 1

        if not scores:
            return []

        term_count = len(terms)
        norm_texts = self.norm_texts
        norm_whys = self.norm_whys
        for doc_id, score in scores.items():
            exact = 1.0 if phrase in norm_texts[doc_id] else 0.4 if phrase in norm_whys[doc_id] else 0.0
            scores[doc_id] = score * (1 + match_counts[doc_id] / term_count + exact)

        is_project = self.is_project
        # Sort retains recency and ID (ascending doc_id) for ties within a scope.
        return sorted(scores, key=lambda i: (-scores[i], not is_project[i], i))


@dataclass(slots=True)
class _CachedCorpus:
    index: _BM25Index
    content_key: _ContentKey
    input_refs: list[ScopedFact] | None = None
    recent_refs: list[ScopedFact] | None = None
    mutation_epoch: int = -1


_content_cache: OrderedDict[_ContentKey, _CachedCorpus] = OrderedDict()
_fast_cache: OrderedDict[_FastKey, _CachedCorpus] = OrderedDict()


def clear_search_index_cache() -> None:
    with _cache_lock:
        _content_cache.clear()
        _fast_cache.clear()


def _content_key(recent: list[ScopedFact]) -> _ContentKey:
    return tuple((f.id, f.updated_at.timestamp(), f.scope, f.text, f.why) for f in recent)


def _get_or_build_index(facts: list[ScopedFact]) -> tuple[_BM25Index, list[ScopedFact]]:
    n = len(facts)
    fast_key: _FastKey = (n, id(facts[0]), id(facts[-1]))
    epoch = _fact_mutation_epoch

    with _cache_lock:
        fast_entry = _fast_cache.get(fast_key)
        if (
            fast_entry is not None
            and fast_entry.mutation_epoch == epoch
            and fast_entry.input_refs is not None
            and fast_entry.recent_refs is not None
            and facts == fast_entry.input_refs
        ):
            _fast_cache.move_to_end(fast_key)
            if fast_entry.content_key in _content_cache:
                _content_cache.move_to_end(fast_entry.content_key)
            return fast_entry.index, fast_entry.recent_refs

    recent = sorted(facts, key=lambda f: (-f.updated_at.timestamp(), f.id))
    ckey = _content_key(recent)

    with _cache_lock:
        cached = _content_cache.get(ckey)
        if cached is not None:
            _content_cache.move_to_end(ckey)
            cached.input_refs = list(facts)
            cached.recent_refs = recent
            cached.mutation_epoch = epoch
            _fast_cache[fast_key] = cached
            _fast_cache.move_to_end(fast_key)
            while len(_fast_cache) > _INDEX_CACHE_MAXSIZE:
                _fast_cache.popitem(last=False)
            return cached.index, recent

    index = _BM25Index.build(recent)
    entry = _CachedCorpus(
        index=index,
        content_key=ckey,
        input_refs=list(facts),
        recent_refs=recent,
        mutation_epoch=epoch,
    )
    with _cache_lock:
        _content_cache[ckey] = entry
        _content_cache.move_to_end(ckey)
        while len(_content_cache) > _INDEX_CACHE_MAXSIZE:
            evicted_key, _ = _content_cache.popitem(last=False)
            stale_fast = [k for k, v in _fast_cache.items() if v.content_key == evicted_key]
            for k in stale_fast:
                _fast_cache.pop(k, None)
        _fast_cache[fast_key] = entry
        _fast_cache.move_to_end(fast_key)
        while len(_fast_cache) > _INDEX_CACHE_MAXSIZE:
            _fast_cache.popitem(last=False)
    return index, recent


def search_facts(facts: list[ScopedFact], query: str = "") -> list[ScopedFact]:
    if not facts:
        return []
    phrase = _normalize(query)
    if not phrase:
        return sorted(facts, key=lambda f: (-f.updated_at.timestamp(), f.id))
    terms = dict.fromkeys(_tokens(phrase))
    if not terms:
        return []
    index, recent = _get_or_build_index(facts)
    ranked = index.rank(phrase, terms)
    return [recent[i] for i in ranked]
