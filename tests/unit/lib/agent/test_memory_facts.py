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
    memory.global_store.save(FactInput(text="a" * 2000, kind="fact", why="Night", pinned=True), "user")
    assert len(memory.search("night", "global", "fact")) == 1
    assert not memory.search("night", "project")
    assert not memory.digest(5)
    assert len(memory.digest(120)) == 120
    assert memory.digest(120).endswith("…")
    assert "short" not in memory.digest(120)
    assert memory.digest().endswith("short")
    memory.project_store.path.write_text("{", encoding="utf-8")
    assert not memory.enabled()
    assert not memory.digest()
