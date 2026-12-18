"""两根 Agent 记忆路由（用户记忆 / 项目记忆）的对称行为。

用真实 ``ProjectManager`` 与 ``tmp_path`` 数据根穿过完整的 FastAPI 栈，断言的是 HTTP
可观察结果：状态码、JSON 形状、正文字节与磁盘落点。
"""

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from lib.agent.agent_memory_paths import project_memory_dir
from lib.agent.agent_memory_store import INDEX_FILENAME, MAX_FILE_BYTES, WIKI_LOG_FILENAME
from lib.i18n.zh import errors as zh_errors
from lib.infra.data_root_layout import DataRootLayout
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import record_migration_failure
from server.http.dependencies import require_project_migration_ok
from server.http.error_handlers import register_error_handlers
from server.routers.agent import agent_memory
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
from tests.fakes import use_project_manager

pytestmark = pytest.mark.usefixtures("bound_db_factory")

USER_BASE = "/api/v1/agent/memory"
PROJECT_BASE = "/api/v1/projects/demo/agent-memory"


@pytest.fixture
def demo_data_root(tmp_path):
    root = tmp_path / "data"
    _demo_dir(root).mkdir(parents=True)
    return root


def _demo_dir(data_root):
    return DataRootLayout(data_root).projects_dir / "demo"


@pytest.fixture
def client(demo_data_root, monkeypatch):
    monkeypatch.setattr(agent_memory, "get_project_manager", lambda: ProjectManager(str(demo_data_root)))

    app = FastAPI()
    app.include_router(agent_memory.user_router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.include_router(
        agent_memory.project_router,
        prefix="/api/v1",
        dependencies=[*AUTH_DEPENDENCIES, Depends(require_project_migration_ok)],
    )
    register_error_handlers(app)
    override_auth(app)
    return TestClient(app)


@pytest.fixture(params=[USER_BASE, PROJECT_BASE], ids=["user", "project"])
def base(request):
    """两级记忆共用一套断言：接口形状对称是本票的核心承诺。"""
    return request.param


def memory_dir(base: str, demo_data_root):
    if base == USER_BASE:
        return DataRootLayout(demo_data_root).user_memory_dir("default")
    return project_memory_dir(_demo_dir(demo_data_root))


class TestListing:
    def test_missing_directory_lists_as_empty(self, client, base, demo_data_root):
        response = client.get(base)

        assert response.status_code == 200
        assert response.json() == {
            "path": str(memory_dir(base, demo_data_root)),
            "index": {
                "exists": False,
                "filename": INDEX_FILENAME,
                "line_count": 0,
                "byte_size": 0,
                "over_limit": False,
            },
            "log": {
                "exists": False,
                "filename": WIKI_LOG_FILENAME,
                "line_count": 0,
                "byte_size": 0,
                "modified_at": None,
            },
            "files": [],
        }

    def test_lists_entries_with_frontmatter_and_index_stats(self, client, base, demo_data_root):
        directory = memory_dir(base, demo_data_root)
        directory.mkdir(parents=True)
        (directory / INDEX_FILENAME).write_text("- tone.md\n", encoding="utf-8")
        (directory / "tone.md").write_text(
            "---\nname: Tone\ndescription: Short lines\ntype: user\n---\nbody\n", encoding="utf-8"
        )
        (directory / "raw.md").write_text("no frontmatter\n", encoding="utf-8")
        (directory / "notes.txt").write_text("invisible\n", encoding="utf-8")
        (directory / "nested").mkdir()
        (directory / "nested" / "deep.md").write_text("invisible\n", encoding="utf-8")

        payload = client.get(base).json()

        assert payload["index"] == {
            "exists": True,
            "filename": INDEX_FILENAME,
            "line_count": 1,
            "byte_size": len("- tone.md"),
            "over_limit": False,
        }
        assert [(entry["name"], entry["frontmatter"]) for entry in payload["files"]] == [
            ("raw.md", None),
            ("tone.md", {"name": "Tone", "description": "Short lines", "type": "user"}),
        ]

    def test_oversized_index_is_flagged_but_still_writable(self, client, base):
        write = client.put(f"{base}/files/{INDEX_FILENAME}", content=b"line\n" * 201)

        assert write.status_code == 200
        assert client.get(base).json()["index"]["over_limit"] is True

    def test_invalid_frontmatter_type_leaves_the_entry_untagged(self, client, base):
        client.put(f"{base}/files/tone.md", content=b"---\nname: Tone\ntype: unknown\n---\n")

        assert client.get(base).json()["files"][0]["frontmatter"] is None


class TestReadWriteDelete:
    def test_upsert_read_and_delete_round_trip(self, client, base, demo_data_root):
        assert client.put(f"{base}/files/tone.md", content=b"first").status_code == 200
        assert client.put(f"{base}/files/tone.md", content=b"second").status_code == 200

        read = client.get(f"{base}/files/tone.md")
        assert read.status_code == 200
        assert read.content == b"second"
        assert read.headers["content-type"] == "text/plain; charset=utf-8"
        assert (memory_dir(base, demo_data_root) / "tone.md").read_bytes() == b"second"

        assert client.delete(f"{base}/files/tone.md").status_code == 200
        assert client.get(f"{base}/files/tone.md").status_code == 404

    def test_reserved_index_is_deletable(self, client, base):
        client.put(f"{base}/files/{INDEX_FILENAME}", content=b"- tone.md\n")

        assert client.delete(f"{base}/files/{INDEX_FILENAME}").status_code == 200
        assert client.get(base).json()["index"]["exists"] is False

    def test_missing_file_reads_404_with_its_error_key(self, client, base):
        response = client.get(f"{base}/files/absent.md")

        assert response.status_code == 404
        assert response.json()["detail"] == zh_errors.MESSAGES["memory_file_not_found"].format(filename="absent.md")

    def test_oversized_body_is_refused(self, client, base, demo_data_root):
        response = client.put(f"{base}/files/tone.md", content=b"x" * (MAX_FILE_BYTES + 1))

        assert response.status_code == 400
        assert response.json()["detail"] == zh_errors.MESSAGES["memory_file_too_large"].format(
            filename="tone.md", limit_kib=256
        )
        assert not (memory_dir(base, demo_data_root) / "tone.md").exists()

    def test_body_at_the_limit_is_accepted(self, client, base):
        assert client.put(f"{base}/files/tone.md", content=b"x" * MAX_FILE_BYTES).status_code == 200

    @pytest.mark.parametrize(
        ("encoded", "decoded"),
        [
            ("notes.txt", "notes.txt"),
            (".hidden.md", ".hidden.md"),
            ("-lead.md", "-lead.md"),
            ("..%5Cescape.md", "..\\escape.md"),
        ],
    )
    def test_illegal_names_are_refused_on_every_method(self, client, base, encoded, decoded):
        for response in (
            client.get(f"{base}/files/{encoded}"),
            client.put(f"{base}/files/{encoded}", content=b"body"),
            client.delete(f"{base}/files/{encoded}"),
        ):
            assert response.status_code == 400
            assert response.json()["detail"] == zh_errors.MESSAGES["memory_invalid_filename"].format(filename=decoded)

    def test_traversal_never_writes_outside_the_memory_directory(self, client, base, demo_data_root):
        response = client.put(f"{base}/files/..%2F..%2Fescape.md", content=b"leak")

        assert response.status_code in {400, 404}
        assert not (demo_data_root / "escape.md").exists()
        assert not (demo_data_root.parent / "escape.md").exists()


class TestClear:
    def test_clear_removes_facts_and_prevents_reimport_without_enabling_memory(self, client, base):
        client.put(f"{base}/files/notes.md", content=b"legacy")
        assert client.post(f"{base}/facts", json={"text": "new", "kind": "fact"}).status_code == 200
        assert len(client.get(f"{base}/facts").json()["facts"]) == 2
        client.put(f"{base}/settings", json={"enabled": False})

        assert client.post(f"{base}/clear").json() == {"cleared": True}
        assert client.get(f"{base}/facts").json()["enabled"] is False
        client.put(f"{base}/files/notes.md", content=b"restored")
        assert client.put(f"{base}/settings", json={"enabled": True}).json()["facts"] == []

    def test_clear_empties_the_directory_without_an_index(self, client, base, demo_data_root):
        client.put(f"{base}/files/tone.md", content=b"body")
        client.put(f"{base}/files/{INDEX_FILENAME}", content=b"- tone.md\n")

        response = client.post(f"{base}/clear")

        assert response.status_code == 200
        directory = memory_dir(base, demo_data_root)
        assert directory.is_dir()
        assert list(directory.iterdir()) == []
        assert client.get(base).json() == {
            "path": str(directory),
            "index": {
                "exists": False,
                "filename": INDEX_FILENAME,
                "line_count": 0,
                "byte_size": 0,
                "over_limit": False,
            },
            "log": {
                "exists": False,
                "filename": WIKI_LOG_FILENAME,
                "line_count": 0,
                "byte_size": 0,
                "modified_at": None,
            },
            "files": [],
        }


class TestProjectScoping:
    def test_unknown_project_is_404(self, client):
        assert client.get("/api/v1/projects/absent/agent-memory").status_code == 404

    def test_project_memory_lands_under_the_project_directory(self, client, demo_data_root):
        client.put(f"{PROJECT_BASE}/files/tone.md", content=b"body")

        assert (project_memory_dir(_demo_dir(demo_data_root)) / "tone.md").read_bytes() == b"body"
        assert not DataRootLayout(demo_data_root).user_memory_dir("default").exists()

    def test_user_memory_is_not_visible_from_the_project_route(self, client):
        client.put(f"{USER_BASE}/files/tone.md", content=b"body")

        assert client.get(PROJECT_BASE).json()["files"] == []

    def test_blocked_migration_freezes_project_writes_but_not_reads(self, client, demo_data_root, monkeypatch):

        client.put(f"{PROJECT_BASE}/files/tone.md", content=b"body")
        record_migration_failure(_demo_dir(demo_data_root), RuntimeError("broken chain"), schema_version=1)
        use_project_manager(monkeypatch, ProjectManager(str(demo_data_root)))

        assert client.get(PROJECT_BASE).status_code == 200
        assert client.get(f"{PROJECT_BASE}/files/tone.md").status_code == 200
        assert client.put(f"{PROJECT_BASE}/files/tone.md", content=b"next").status_code == 409
        assert client.delete(f"{PROJECT_BASE}/files/tone.md").status_code == 409
        assert client.post(f"{PROJECT_BASE}/clear").status_code == 409
        assert client.put(f"{USER_BASE}/files/tone.md", content=b"body").status_code == 200


class TestSearchAndRebuild:
    def test_search_syncs_ui_and_external_edits_and_supports_rebuild(self, client, base, demo_data_root):
        put = client.put(
            f"{base}/files/style.md",
            content="---\nname: 画面规范\ndescription: 低饱和电影感\ntype: project\n---\n参见 [[pacing]]，保持冷灰基调。\n".encode(),
        )
        assert put.status_code == 200

        search = client.get(f"{base}/search", params={"q": "冷灰基调"})
        assert search.status_code == 200
        body = search.json()
        assert body["indexed_files"] == 1
        assert [hit["filename"] for hit in body["hits"]] == ["style.md"]
        assert body["hits"][0]["links"] == ["pacing"]

        (memory_dir(base, demo_data_root) / "style.md").write_text(
            "---\nname: 画面规范\ndescription: 暖金逆光\ntype: project\n---\n改为暖金逆光质感。\n",
            encoding="utf-8",
        )
        updated = client.get(f"{base}/search", params={"q": "暖金逆光"})
        assert updated.status_code == 200
        assert [hit["filename"] for hit in updated.json()["hits"]] == ["style.md"]

        rebuild = client.post(f"{base}/rebuild-index")
        assert rebuild.status_code == 200
        assert rebuild.json() == {"rebuilt": True, "indexed_files": 1}


class TestAuthentication:
    def test_routes_require_login(self, demo_data_root, monkeypatch):
        monkeypatch.setattr(agent_memory, "get_project_manager", lambda: ProjectManager(str(demo_data_root)))

        app = FastAPI()
        app.include_router(agent_memory.user_router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
        register_error_handlers(app)

        with TestClient(app) as client:
            assert client.get(USER_BASE).status_code == 401


def test_atomic_fact_crud_and_toggles(client, base):
    url = f"{base}/facts"
    data = {"text": "  Quiet scene ", "kind": "style", "why": "space", "pinned": True}
    fact = client.post(url, json=data).json()
    assert fact["text"] == "Quiet scene"
    assert fact["origin"] == "user"
    assert fact["project_name"] == ("demo" if base == PROJECT_BASE else None)
    duplicate = client.post(url, json={"text": "quiet  SCENE", "kind": "decision", "why": None, "pinned": False})
    assert duplicate.status_code == 409
    assert duplicate.json()["diagnostic"] == {"code": "memory_duplicate", "existing_id": fact["id"]}
    assert client.get(url).json()["facts"] == [fact]
    item = f"{url}/{fact['id']}"
    edited = client.put(item, json={**data, "text": "Quiet night"}).json()
    assert client.get(url).json()["facts"] == [edited]
    assert client.post(url, json={**data, "text": " "}).status_code == 422
    assert client.put(f"{base}/settings", json={"enabled": False}).json()["facts"] == []
    assert client.get(f"{PROJECT_BASE}/facts").json()["global_enabled"] == (base == PROJECT_BASE)
    assert client.put(f"{base}/settings", json={"enabled": True}).json()["facts"] == [edited]
    assert client.delete(item).status_code == 200
    assert client.get(url).json()["facts"] == []
    assert client.delete(item).status_code == 404
