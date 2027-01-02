from concurrent.futures import ThreadPoolExecutor

import pytest

from lib.agent.memory_facts import FactInput, SessionMemory
from lib.infra.data_root_layout import DataRootLayout
from lib.project.project_activity import recorded_project_activity


@pytest.fixture
def memory(tmp_path):
    layout = DataRootLayout(tmp_path)
    project_dir = layout.projects_dir / "demo"
    project_dir.mkdir(parents=True)
    return SessionMemory(layout, "default", project_dir)


@pytest.mark.parametrize("scope", ["project", "global"])
def test_one_time_import(memory, scope):
    store = memory.store(scope)
    directory = store.legacy.directory
    directory.mkdir(parents=True)
    path = directory / "MEMORY.md"
    original = "---\ntype: user\ndescription: 光影\n---\n- 逆光\n- 低对比度"
    path.write_text(original, encoding="utf-8")
    (directory / "主题.md").write_text("逆光\n\n夜景", encoding="utf-8")
    with ThreadPoolExecutor(max_workers=3) as pool:
        a, b, c = pool.map(lambda _: store.active(), range(3))
    assert a == b == c
    assert [f.text for f in a] == ["逆光", "低对比度", "夜景"]
    assert all(f.origin == "migrated" for f in a)
    assert a[0].why == "光影"
    store.archive(a[0].id)
    assert path.read_text(encoding="utf-8") == original
    assert type(store)(directory, store.legacy.project_dir).active() == a[1:]


def test_only_project_fact_mutations_record_activity(memory):
    store = memory.project_store
    project = store.legacy.project_dir
    store.legacy.directory.mkdir(parents=True)
    (store.legacy.directory / "notes.md").write_text("legacy", encoding="utf-8")
    [imported] = store.active()
    data = FactInput(text="new", kind="fact")
    memory.global_store.save(data, "user")
    assert recorded_project_activity(project) is None

    saved = store.save(data, "agent")
    stamp = recorded_project_activity(project)
    assert stamp is not None
    assert stamp >= saved.updated_at
    store.archive(imported.id)
    archived = store.load().facts[0]
    stamp = recorded_project_activity(project)
    assert stamp is not None
    assert stamp >= archived.updated_at


def test_digest_budget_priority_and_search(memory):
    assert not memory.digest()
    memory.project_store.save(FactInput(text="short", kind="constraint"), "agent")
    memory.global_store.save(FactInput(text="a" * 2000, kind="fact", why="Night"), "user")
    assert len(memory.search("night", "global", "fact")) == 1
    assert not memory.search("night", "project")
    assert "Additional memories via memory_search: 2" in memory.digest(5)
    assert "short" in memory.digest(120)
    assert "a" * 10 not in memory.digest()
    assert "Additional memories via memory_search: 1" in memory.digest()
    memory.project_store.path.write_text("{", encoding="utf-8")
    assert not memory.enabled()
    assert not memory.digest()


def test_legacy_snapshot_and_single_undo(memory):
    import json

    store = memory.global_store
    first = store.save(FactInput(text="old", kind="style", why="reason"), "user")
    state = json.loads(store.path.read_text())
    state["facts"][0]["pinned"] = True
    store.path.write_text(json.dumps(state))
    assert store.active() == [first]
    second = store.save(FactInput(text="two", kind="fact"), "agent", first.id)
    third = store.save(FactInput(text="three", kind="decision", why=None), "agent", first.id)
    assert third.previous.text == "two"
    assert third.previous.why == "reason"
    assert store.change(first.id, "undo") == second.model_copy(update={"previous": None})


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("夜景 35mm", "35mm 拍青灰夜景"),
        ("冷色调 暗", "画面偏冷色调、整体偏暗"),
        ("16:9", "16:9"),
        ("Ｓ-Log3 ４Ｋ", "S-Log3 4K"),
        ("暗", "画面偏冷色调、整体偏暗"),
        ("京 都", "京都"),
        ("4", None),
        ("16:90", None),
        ("35", None),
    ],
)
def test_search_terms(memory, query, expected):
    for text in ("35mm 拍青灰夜景", "画面偏冷色调、整体偏暗", "16:9", "S-Log3 4K", "京都", "夜景", "116:9"):
        memory.project_store.save(FactInput(text=text, kind="style"), "agent")
    hits = memory.search(query)
    assert (hits[0].text if hits else None) == expected


def test_search_compound_token_boundaries(memory):
    for text in ("Aspect ratio:16:9", "Use 35mm-lens for night exteriors", "116:9 framing", "Use S-Log3-to-Rec709 LUT"):
        memory.project_store.save(FactInput(text=text, kind="style"), "agent")
    assert [f.text for f in memory.search("16:9")] == ["Aspect ratio:16:9"]
    assert not memory.search("35")
    assert not memory.search("Log3:to")
    for term in ("S-Log3", "Log3-to", "to-Rec709"):
        assert [f.text for f in memory.search(term)] == ["Use S-Log3-to-Rec709 LUT"]
    assert [f.text for f in memory.search("35mm")] == ["Use 35mm-lens for night exteriors"]


def test_search_prioritizes_body_scope_and_phrase(memory):
    for store in (memory.project_store, memory.global_store):
        store.save(FactInput(text="blue hour", kind="style"), "agent")
    memory.project_store.save(FactInput(text="hour blue", kind="style"), "agent")
    memory.project_store.save(FactInput(text="dusk", why="blue hour", kind="style"), "agent")
    hits = memory.search("blue hour")
    assert [f.text for f in hits] == ["blue hour", "blue hour", "hour blue", "dusk"]
    assert hits[0].scope == "project"
    assert memory.search()[0].text == "dusk"


def _naive_search_facts(facts, query: str = ""):
    import math
    from collections import Counter

    from lib.agent.memory_search import _bm25, _normalize, _tokens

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
    return [recent[i] for i in sorted(scores, key=lambda i: (-scores[i], recent[i].scope != "project"))]


def test_cached_bm25_matches_naive_across_cjk_english_compounds_and_mutations():
    from datetime import UTC, datetime, timedelta

    from lib.agent.memory_facts import ScopedFact
    from lib.agent.memory_search import (
        _INDEX_CACHE_MAXSIZE,
        _content_cache,
        _fast_cache,
        clear_search_index_cache,
        search_facts,
    )

    clear_search_index_cache()
    base = datetime(2026, 1, 1, tzinfo=UTC)
    samples = [
        ("35mm-lens 拍青灰夜景 S-Log3-to-Rec709", "冷色调暗部保留", "project", 0),
        ("35mm-lens 拍青灰夜景 S-Log3-to-Rec709", "冷色调暗部保留", "global", 0),
        ("Aspect ratio:16:9 and 16:9 framing a-a-a", "ratio:16:9 delivery", "project", 1),
        ("偏 暗 的 夜景 暗部 细节", "暗", "global", 2),
        ("画面偏冷色调、整体偏暗，京都夜雨逆光", "京 都 风格", "project", 3),
        ("S-Log3 4K master HDR10-pq", "Use S-Log3-to-Rec709 LUT", "global", 3),
        ("blue hour dusk", "blue hour", "project", 4),
        ("hour blue", None, "global", 4),
        ("repeat a-a and b:b:b tokens", "a-a why", "project", 5),
        ("纯中文无标点长句测试电影级逆光冷青色调霓虹倒影", "导演风格统一约束", "global", 6),
    ]
    facts = [
        ScopedFact(
            id=f"id-{idx:02d}",
            text=text,
            kind="style",
            why=why,
            origin="agent",
            created_at=base + timedelta(seconds=ts),
            updated_at=base + timedelta(seconds=ts),
            scope=scope,
            project_name="demo" if scope == "project" else None,
        )
        for idx, (text, why, scope, ts) in enumerate(samples)
    ]

    queries = [
        "",
        "   ",
        "!!!",
        "夜景 35mm",
        "冷色调 暗",
        "暗",
        "暗 夜景",
        "京 都",
        "16:9",
        "ratio:16:9",
        "S-Log3",
        "Log3-to",
        "Log3:to",
        "S-Log3-to-Rec709",
        "a",
        "a-a",
        "b:b",
        "blue hour",
        "Ｓ-Log3 ４Ｋ",
        "霓虹倒影 逆光",
        "不存在的词",
    ]
    # Run twice to exercise both cold build and warm cache hits.
    for _ in range(2):
        for q in queries:
            assert [f.id for f in search_facts(facts, q)] == [f.id for f in _naive_search_facts(facts, q)], q

    # Copy list with new ScopedFact instances (content-key cache hit)
    copied = [f.model_copy() for f in facts]
    for q in ("16:9", "暗", "Log3-to", "blue hour"):
        got = search_facts(copied, q)
        expected = _naive_search_facts(copied, q)
        assert [f.id for f in got] == [f.id for f in expected]
        assert all(any(item is src for src in copied) for item in got)

    # In-place mutation of ScopedFact invalidates fast identity cache immediately
    facts[0].text = "unique_mutated_token_xyz"
    assert [f.id for f in search_facts(facts, "unique_mutated_token_xyz")] == ["id-00"]
    assert [f.id for f in search_facts(facts, "35mm-lens")] == [f.id for f in _naive_search_facts(facts, "35mm-lens")]

    # List append / pop / replacement invalidates cache
    extra = ScopedFact(
        id="id-99",
        text="brand_new_appended_fact",
        kind="fact",
        why="extra",
        origin="user",
        created_at=base + timedelta(seconds=99),
        updated_at=base + timedelta(seconds=99),
        scope="project",
        project_name="demo",
    )
    facts.append(extra)
    assert [f.id for f in search_facts(facts, "brand_new_appended_fact")] == ["id-99"]
    facts.pop()
    assert search_facts(facts, "brand_new_appended_fact") == []

    # Cache stays bounded at _INDEX_CACHE_MAXSIZE
    for i in range(_INDEX_CACHE_MAXSIZE + 8):
        corpus = [
            ScopedFact(
                id=f"c-{i}",
                text=f"corpus token {i}",
                kind="fact",
                why=None,
                origin="agent",
                created_at=base,
                updated_at=base,
                scope="project",
                project_name="demo",
            )
        ]
        assert [f.id for f in search_facts(corpus, f"token {i}")] == [f"c-{i}"]
    assert len(_content_cache) <= _INDEX_CACHE_MAXSIZE
    assert len(_fast_cache) <= _INDEX_CACHE_MAXSIZE
