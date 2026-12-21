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
