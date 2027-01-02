import io
import json
import shutil
import stat
import tarfile
import zipfile

import httpx2
import pytest

from lib.agent.skill_files import MAX_BYTES, Skill, own_hash, read_folder, read_lock
from lib.agent.skill_manager import SkillManager
from lib.agent.skill_packages import GitHubSource, export_zip, search, unpack
from lib.infra.api_errors import ConflictError
from lib.project.project_manager import ProjectManager


def _text(name: str, description: str = "example") -> bytes:
    return f"---\nname: {name}\ndescription: {description}\n---\nInstructions".encode()


@pytest.mark.parametrize("raw", ["icon.svg", "foo/bar", "null", "123", "a" * 33, "-invalid"])
def test_invalid_skill_icon_is_ignored(raw):
    content = _text("guide").replace(b"name:", f"icon: {raw}\nname:".encode())
    assert "icon" not in Skill("guide", {"SKILL.md": content}, "global", {}).describe()


def test_skill_icon_survives_fork_and_can_be_changed_or_cleared():
    content = _text("guide").replace(b"name:", b"metadata:\n  icon: ' File-Text '\nname:")
    skill = Skill("guide", {"SKILL.md": content}, "global", {})
    copy = skill.with_frontmatter(name="copy", fork=True)
    assert copy.describe()["icon"] == "file-text"
    changed = copy.with_frontmatter(name="copy", icon="camera")
    assert changed.describe()["icon"] == "camera"
    assert "icon" not in changed.with_frontmatter(name="copy", icon="").describe()


def test_fork_requires_skill_markdown():
    with pytest.raises(ValueError, match=r"Missing SKILL\.md"):
        Skill("original", {}, "unmanaged", {}).with_frontmatter(name="copy", fork=True)


@pytest.mark.parametrize(
    ("body", "description"), [(b"# Guide\nWrite dialogue.\n", "Write dialogue."), (b"# Guide", "original")]
)
def test_fork_plain_markdown_preserves_body_and_builds_valid_metadata(body, description):
    original = Skill("original", {"SKILL.md": body}, "unmanaged", {})
    copy = original.with_frontmatter(name="copy", title="My guide", fork=True)
    assert copy.metadata().name == "copy"
    assert copy.metadata().title == "My guide"
    assert copy.metadata().description == description
    assert copy.files["SKILL.md"].endswith(body)
    assert copy.entry.get("sourceType") == "local"


def test_clean_hash_matches_cli_and_ignores_caches(tmp_path):
    (tmp_path / "SKILL.md").write_bytes(b"a\r\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/b.md").write_bytes(b"b\n")
    for path in (
        "__pycache__/code",
        "docs/tmp.pyc",
        ".git/config",
        ".DS_Store",
        ".venv/foo",
        "node_modules/lib",
        ".pytest_cache/results",
        "__pypackages__/lib",
        "metadata.json",
    ):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_bytes(b"generated")
    assert own_hash(read_folder(tmp_path)) == "b22c4d22aa319d2924312fa18fcbfedc88fa89c74dbd8f298c683e1caf7b7f24"
    assert own_hash({"a": b"\0\r\n"}) != own_hash({"a": b"\0\n"})


def test_priority_toggles_create_and_uninstall(tmp_path, monkeypatch):
    monkeypatch.delenv("ARCREEL_PROFILE_DIR")
    pm = ProjectManager(tmp_path)
    shared = SkillManager(pm)
    name = "edit-video"
    shared.change(
        "install", "global", [name], packages=[Skill(name, {"SKILL.md": _text(name, "shared")}, "global", {})]
    )
    project = pm.create_project("demo")
    local = SkillManager(pm, "demo")
    projected = project / ".agents/skills" / name
    bridge = project / ".claude/skills" / name / "SKILL.md"
    lock = project / "skills-lock.json"
    assert not lock.exists()
    assert not projected.is_symlink()
    assert bridge.read_bytes() == _text(name, "shared")
    assert shared.root in pm.layout.system_dirs
    local.change("install", "project", [name], packages=[Skill(name, {"SKILL.md": _text(name)}, "project", {})])
    assert bridge.read_bytes() == _text(name)
    cli = json.loads(lock.read_text())
    assert cli == {
        "version": 2,
        "skills": {
            name: {
                "sourceType": "local",
                "source": f"./.arcreel/skills/{name}",
                "computedHash": own_hash(read_folder(projected)),
            }
        },
    }
    local.change("toggle", "project", [name], enabled=False)
    assert bridge.read_bytes() == _text(name, "shared")
    assert not lock.exists()
    shared.change("toggle", "global", [name], enabled=False)
    assert b"edit-video" in bridge.read_bytes()
    assert bridge.read_bytes() != _text(name, "shared")
    local.change("toggle", "builtin", [name], enabled=False)
    assert not projected.exists()
    assert not bridge.exists()
    local.change("toggle", "project", [name], enabled=True)
    assert bridge.read_bytes() == _text(name)
    assert read_lock(project) == cli
    local.change("remove", "project", [name])
    assert not lock.exists()
    assert not (local.root / name).exists()
    assert not bridge.exists()
    shared.change("toggle", "global", [name], enabled=True)
    assert bridge.read_bytes() == _text(name, "shared")


def test_cli_install_update_and_remove_preserve_projection_boundaries(tmp_path, monkeypatch):
    monkeypatch.delenv("ARCREEL_PROFILE_DIR")
    pm = ProjectManager(tmp_path)
    project = pm.create_project("demo")
    manager = SkillManager(pm, "demo")
    root = project / ".agents/skills"
    path = root / "demo"
    path.mkdir()
    (path / ".venv").mkdir()
    (path / ".venv/python").symlink_to("missing")
    lock = project / "skills-lock.json"
    source = manager.root / "demo"
    for version in ("first", "updated"):
        content = _text("demo", version)
        (path / "SKILL.md").write_bytes(content)
        entry = {"source": "org/repo", "sourceType": "github", "computedHash": own_hash({"SKILL.md": content})}
        builtin = {**entry, "computedHash": own_hash(read_folder(root / "edit-video"))}
        lock.write_text(json.dumps({"version": 2, "skills": {"demo": entry, "edit-video": builtin}}))
        assert manager.get("project", "demo").files == {"SKILL.md": content}
        assert (source / "SKILL.md").read_bytes() == content
        assert not (source / ".venv").exists()
        assert not (manager.root / "edit-video").exists()
        assert read_lock(project)["skills"] == {"demo": entry}
        assert read_lock(manager.root)["skills"]["demo"]["computedHash"] == entry["computedHash"]
    shutil.rmtree(path)
    lock.write_text(json.dumps({"version": 2, "skills": {}}))
    assert not any(item["name"] == "demo" for item in manager.list())
    assert not source.exists()
    assert "demo" not in read_lock(manager.root)["skills"]
    pm.sync_agent_profile(project)
    assert not path.exists()


def test_skill_links_outside_caches_are_rejected(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/run.py").symlink_to("missing")
    with pytest.raises(ValueError, match="Skill links"):
        read_folder(tmp_path)


def test_v1_lock_preserves_market_provenance_and_global_edits(tmp_path):
    pm = ProjectManager(tmp_path)
    manager = SkillManager(pm)
    path = manager.root / "my-skill"
    path.mkdir(parents=True)
    (path / "__pycache__").mkdir()
    (path / "__pycache__/link").symlink_to("missing")
    text = _text("my-skill")
    (path / "SKILL.md").write_bytes(text)
    entry = {"source": "example", "sourceType": "market", "skillVersion": "1.2", "computedHash": "old"}
    (manager.root / "skills-lock.json").write_text(json.dumps({"version": 1, "skills": {"my-skill": entry}}))
    manager.change("toggle", "global", ["my-skill"], enabled=False)
    assert read_lock(manager.root)["skills"]["my-skill"] == entry
    with pytest.raises(ConflictError):
        manager.change("remove", "global", ["my-skill"])
    manager.change("remove", "global", ["my-skill"], confirm_overwrite=True)
    [backup] = (manager.root / ".trash").rglob("SKILL.md")
    assert backup.read_bytes() == text
    assert not (backup.parent / "__pycache__").exists()
    assert read_lock(manager.root)["version"] == 2


def _tar(link=False, *, root_skill=True):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        if not root_skill:
            readme = tarfile.TarInfo("repo-main/CLAUDE.md")
            readme.type = tarfile.SYMTYPE
            readme.linkname = "AGENTS.md"
            tar.addfile(readme)
        for path, content in {
            "SKILL.md": _text("root"),
            "skills/a/SKILL.md": _text("a"),
            "skills/a/scripts/run.py": b"print(1)",
            "deep/nested/b/SKILL.md": _text("b"),
        }.items():
            if not root_skill and path == "SKILL.md":
                continue
            item = tarfile.TarInfo("repo-main/" + path)
            if link:
                item.type = tarfile.SYMTYPE
                item.linkname = "elsewhere"
            item.size = len(content)
            tar.addfile(item, io.BytesIO(content))
    return data.getvalue()


async def test_discover_multiple_skills_search_and_offline_fallback(tmp_path):
    data = _tar()

    def respond(request):
        if request.url.host == "proxy.test":
            assert str(request.url) == "https://proxy.test/https://codeload.github.com/org/repo/tar.gz/v1"
            return httpx2.Response(200, content=data)
        if request.url.path.endswith("/search") and request.url.params["q"] == "writer":
            return httpx2.Response(200, json={"skills": [{"name": "a", "source": "org/repo"}]})
        raise httpx2.ConnectError("offline")

    source = GitHubSource.parse("org/repo@v1")
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        assert await search(client, "writer") == [{"name": "a", "source": "org/repo"}]
        assert await search(client, "empty") == []
        packages = unpack(await source.download(client, "https://proxy.test"), source)
        details = {s.name: s.describe(detail=True) for s in packages}
    assert set(details) == {"root", "a", "b"}
    assert details["a"]["has_scripts"]
    assert details["root"]["files"][0].path == "SKILL.md"
    [single] = unpack(_tar(root_skill=False), GitHubSource.parse("https://github.com/org/repo/tree/v1/skills/a"))
    assert unpack(export_zip(single))[0].files == single.files
    manager = SkillManager(ProjectManager(tmp_path))
    selected = [s for s in packages if s.name != "root"]
    manager.change("install", "global", ["a", "b"], packages=selected)
    assert read_lock(manager.root)["skills"]["a"]["subpath"] == "skills/a"
    assert not (manager.root / "root").exists()


@pytest.mark.parametrize("path", ["../bad", "/absolute", "C:/drive", "a\\bad", "link"])
def test_reject_unsafe_members(path):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("SKILL.md", _text("demo"))
        info = zipfile.ZipInfo(path)
        if path == "link":
            info.external_attr = stat.S_IFLNK << 16
        archive.writestr(info, "target")
    with pytest.raises(ValueError, match=r"Invalid archive path|Unsupported zip member"):
        unpack(data.getvalue())


def test_reject_tar_links_and_oversized_archives():
    with pytest.raises(ValueError, match="Unsupported tar member"):
        unpack(_tar(link=True), GitHubSource.parse("org/repo"))
    with pytest.raises(ValueError, match="Archive too large"):
        unpack(bytes(MAX_BYTES + 1))


@pytest.mark.parametrize("same", [True, False])
def test_runtime_adoption_recovers_matching_copy_without_claiming_conflicts(tmp_path, same):
    pm = ProjectManager(tmp_path)
    project = pm.create_project("demo")
    manager = SkillManager(pm, "demo")
    runtime = project / ".agents/skills/author"
    portable = manager.root / "author"
    runtime.mkdir(parents=True)
    portable.mkdir(parents=True)
    (runtime / "SKILL.md").write_bytes(_text("author"))
    original = _text("author") if same else _text("author", "independent")
    (portable / "SKILL.md").write_bytes(original)

    for _ in range(2):
        row = next(r for r in manager.list(effective_only=True) if r["name"] == "author")
        assert row["scope"] == ("project" if same else "unmanaged")
        assert (portable / "SKILL.md").read_bytes() == original
        assert (runtime / "SKILL.md").read_bytes() == _text("author")
        if same:
            assert read_lock(manager.root)["skills"]["author"]["ownHash"] == own_hash(read_folder(runtime))
        else:
            assert "author" not in read_lock(manager.root)["skills"]


def test_runtime_edit_keeps_external_local_directory(tmp_path):
    pm = ProjectManager(tmp_path)
    project = pm.create_project("demo")
    manager = SkillManager(pm, "demo")
    entry = {"sourceType": "local", "source": "../library/author"}
    package = Skill("author", {"SKILL.md": _text("author")}, "project", entry)
    manager.change("install", "project", ["author"], packages=[package])
    updated = _text("author", "updated")
    (project / ".agents/skills/author/SKILL.md").write_bytes(updated)
    assert manager.get("project", "author").files["SKILL.md"] == updated
    for root in (project, manager.root):
        assert read_lock(root)["skills"]["author"]["source"] == "../library/author"


def test_runtime_skill_adoption_and_iteration(tmp_path):
    pm = ProjectManager(tmp_path)
    project = pm.create_project("demo")
    manager = SkillManager(pm, "demo")
    runtime = project / ".agents/skills/author"
    guide = runtime / "references/guide.md"
    guide.parent.mkdir(parents=True)
    (runtime / "scripts").mkdir()
    (runtime / "scripts/helper.py").write_bytes(b"print(1)")
    (runtime / ".DS_Store").write_bytes(b"cache")
    for content in (None, b"---\nname: [", _text("different"), _text("author", " ")):
        if content:
            (runtime / "SKILL.md").write_bytes(content)
        assert next(r for r in manager.list() if r["name"] == "author")["scope"] == "unmanaged"
        assert not (manager.root / "author").exists()

    (runtime / "SKILL.md").write_bytes(_text("author"))
    for version in (b"first", b"edited"):
        guide.write_bytes(version)
        row = next(r for r in manager.list(effective_only=True) if r["name"] == "author")
        assert row["scope"] == "project"
        assert not row["modified"]
        assert not row["projection_modified"]
        files = read_folder(runtime)
        assert manager.get("project", "author").files == files
        assert not (manager.root / "author/.DS_Store").exists()
        assert (project / ".claude/skills/author/references/guide.md").read_bytes() == version
        assert read_lock(manager.root)["skills"]["author"] == {
            "sourceType": "local",
            "source": "author",
            "computedHash": own_hash(files),
            "ownHash": own_hash(files),
        }
    manager.change("toggle", "project", ["author"], enabled=False)
    assert not runtime.exists()
    manager.change("toggle", "project", ["author"], enabled=True)
    assert guide.read_bytes() == b"edited"
    manager.change("remove", "project", ["author"])
    assert not runtime.exists()


@pytest.mark.parametrize("source", ["market", "github", "zip"])
def test_runtime_edits_preserve_installed_skill_provenance(tmp_path, source):
    pm = ProjectManager(tmp_path)
    project = pm.create_project("demo")
    manager = SkillManager(pm, "demo")
    package = Skill("demo", {"SKILL.md": _text("demo")}, "project", {"sourceType": source})
    manager.change("install", "project", ["demo"], packages=[package])
    (project / ".agents/skills/demo/SKILL.md").write_bytes(_text("demo", "changed"))
    row = next(r for r in manager.list() if r["name"] == "demo")
    assert row["modified"]
    assert row["projection_modified"]
    assert manager.get("project", "demo").files == package.files
    assert read_lock(manager.root)["skills"]["demo"]["sourceType"] == source


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_unpack_rejects_zip_codecs_without_bounded_output(method):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", method) as archive:
        archive.writestr("SKILL.md", _text("guide"))
    with pytest.raises(ValueError, match="Unsupported zip member"):
        unpack(data.getvalue())


def test_unpack_streams_deflated_members_in_bounded_reads(monkeypatch):
    data = io.BytesIO()
    content = b"x" * (1024 * 1024)
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("SKILL.md", _text("guide"))
        archive.writestr("extra", content)
    read = zipfile.ZipExtFile.read

    def bounded_read(member, size=-1):
        assert 0 < size < len(content)
        return read(member, size)

    monkeypatch.setattr(zipfile.ZipExtFile, "read", bounded_read)
    assert unpack(data.getvalue())[0].files["extra"] == content


def test_unpack_rejects_more_bytes_than_declared(monkeypatch):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("SKILL.md", _text("guide"))
        archive.writestr("extra", b"x" * 1024)
    original = zipfile.ZipFile.infolist

    def understated(archive):
        items = original(archive)
        items[-1].file_size = 0
        items[-1].CRC = 0
        return items

    monkeypatch.setattr(zipfile.ZipFile, "infolist", understated)
    with pytest.raises((ValueError, zipfile.BadZipFile)):
        unpack(data.getvalue())


def test_shared_skill_cache_invalidates_on_external_file_and_lock_edits(tmp_path):
    from lib.agent.skill_files import (
        _SHARED_SOURCES_CACHE_MAX_ENTRIES,
        _shared_sources_cache,
        clear_skill_caches,
        load_shared_skill_sources,
    )

    clear_skill_caches()
    pm = ProjectManager(tmp_path)
    global_skill = pm.layout.global_skills_dir / "ext-skill"
    (global_skill / "scripts").mkdir(parents=True)
    (global_skill / "SKILL.md").write_bytes(_text("ext-skill", "v1"))
    (global_skill / "scripts" / "run.py").write_bytes(b"print('v1')\n")

    project = pm.create_project("demo")
    manager = SkillManager(pm, "demo")
    row = next(r for r in manager.list() if r["name"] == "ext-skill")
    assert row["description"] == "v1"
    assert row["enabled"] is True
    v1_hash = row["computed_hash"]

    # External in-place edit of SKILL.md must invalidate immediately (no stale cache).
    (global_skill / "SKILL.md").write_bytes(_text("ext-skill", "v2-updated-description"))
    row = next(r for r in manager.list() if r["name"] == "ext-skill")
    assert row["description"] == "v2-updated-description"
    assert row["computed_hash"] != v1_hash
    v2_hash = row["computed_hash"]

    # External in-place edit of nested script file must also invalidate immediately.
    (global_skill / "scripts" / "run.py").write_bytes(b"print('v3-changed')\n")
    row = next(r for r in manager.list() if r["name"] == "ext-skill")
    assert row["computed_hash"] != v2_hash

    # External edit to global skills-lock.json must invalidate global_disabled immediately.
    lock_path = pm.layout.global_skills_dir / "skills-lock.json"
    lock_path.write_text(json.dumps({"version": 2, "skills": {}, "disabled": ["global:ext-skill"]}), encoding="utf-8")
    row = next(r for r in manager.list() if r["name"] == "ext-skill")
    assert row["enabled"] is False
    assert row["global_disabled"] is True
    assert not (project / ".agents/skills/ext-skill").exists()

    # External edit to a custom builtin profile file must also invalidate immediately.
    custom_profile = tmp_path / "custom-profile"
    builtin_md = custom_profile / ".agents/skills/demo-builtin/SKILL.md"
    builtin_md.parent.mkdir(parents=True)
    builtin_md.write_bytes(_text("demo-builtin", "builtin-v1"))
    mapping = {".agents/skills/demo-builtin/SKILL.md": ".agents/skills/demo-builtin/SKILL.md"}
    s1 = load_shared_skill_sources(custom_profile, mapping, pm.layout.global_skills_dir)
    assert s1.skills["builtin", "demo-builtin"].metadata().description == "builtin-v1"
    builtin_md.write_bytes(_text("demo-builtin", "builtin-v2-longer"))
    s2 = load_shared_skill_sources(custom_profile, mapping, pm.layout.global_skills_dir)
    assert s2.skills["builtin", "demo-builtin"].metadata().description == "builtin-v2-longer"

    # Bounded LRU eviction keeps _shared_sources_cache at or below _SHARED_SOURCES_CACHE_MAX_ENTRIES.
    for idx in range(_SHARED_SOURCES_CACHE_MAX_ENTRIES + 6):
        g_dir = tmp_path / f"global-root-{idx}"
        g_dir.mkdir()
        load_shared_skill_sources(custom_profile, mapping, g_dir)
    assert len(_shared_sources_cache) <= _SHARED_SOURCES_CACHE_MAX_ENTRIES


def test_warm_skill_manager_list_avoids_redundant_disk_reads_and_reconciles_dirty(tmp_path, monkeypatch):
    import lib.agent.profile_manifest as pm_mod
    import lib.agent.skill_files as sf_mod
    import lib.agent.skill_manager as sm_mod

    pm = ProjectManager(tmp_path)
    global_skill = pm.layout.global_skills_dir / "cached-skill"
    global_skill.mkdir(parents=True)
    (global_skill / "SKILL.md").write_bytes(_text("cached-skill", "initial"))
    project = pm.create_project("demo")
    manager = SkillManager(pm, "demo")
    # Warm cache with an initial list().
    first = {r["name"]: r for r in manager.list()}
    assert first["cached-skill"]["description"] == "initial"

    read_calls = 0
    orig_read_folder = sf_mod.read_folder

    def _counting_read_folder(*args, **kwargs):
        nonlocal read_calls
        read_calls += 1
        return orig_read_folder(*args, **kwargs)

    monkeypatch.setattr(sf_mod, "read_folder", _counting_read_folder)
    monkeypatch.setattr(pm_mod, "read_folder", _counting_read_folder)
    monkeypatch.setattr(sm_mod, "read_folder", _counting_read_folder)

    # Warm list() should hit caches with zero full read_folder() fallbacks.
    second = {r["name"]: r for r in manager.list()}
    assert second["cached-skill"]["description"] == "initial"
    assert read_calls == 0

    # External edit to projected runtime file must still reconcile and mark projection_modified.
    (project / ".agents/skills/cached-skill/SKILL.md").write_bytes(_text("cached-skill", "locally-edited-runtime"))
    third = {r["name"]: r for r in manager.list()}
    assert third["cached-skill"]["description"] == "locally-edited-runtime"
    assert third["cached-skill"]["modified"] is True
    assert third["cached-skill"]["projection_modified"] is True


@pytest.mark.parametrize(
    "source",
    [
        "name: demo\ndescription: Simple ASCII\nuser-invocable: true",
        "name: demo\ndescription: 中文描述 🎬\nmetadata:\n  title: 剪辑助手\n  icon: Film\n  author: Studio",
        "name: demo\ndescription: |\n  Multi-line\n  description body\nuser-invocable: false",
        "name: demo\ndescription: 'quoted: colon: value'",
        "",
        "- just\n- a\n- list",
    ],
)
def test_safe_load_yaml_matches_stdlib_safe_load(source):
    import yaml

    from lib.agent.profile_frontmatter import FrontmatterError, parse_skill_text, safe_load_yaml

    assert safe_load_yaml(source) == yaml.safe_load(source)
    if source.startswith("name:"):
        meta = parse_skill_text(f"---\n{source}\n---\nBody\n")
        assert meta.name == "demo"
    else:
        with pytest.raises(FrontmatterError):
            parse_skill_text(f"---\n{source}\n---\nBody\n")


def test_safe_load_yaml_invalid_yaml_raises_frontmatter_error():
    from lib.agent.profile_frontmatter import FrontmatterError, parse_skill_text

    with pytest.raises(FrontmatterError, match="invalid YAML"):
        parse_skill_text("---\nname: [unterminated\ndescription: oops\n---\nBody\n")
