"""Tests for ``lib.agent.profile_manifest`` module utilities.

仅覆盖 manifest 模块本身的 utility（sha256、load/save、enumerate、deterministic
序列化、schema_version 兼容性）。决策表 15 行的端到端测试在
``tests/test_project_manager_symlink.py`` 里覆盖。
"""

import json
from pathlib import Path

import pytest

from lib.agent.profile_manifest import (
    EXPECTED_PROFILE_ID,
    LOCK_FILENAME,
    MANIFEST_FILENAME,
    MANIFEST_SCHEMA_VERSION,
    Manifest,
    _normalize_profile_rel_path,
    enumerate_dest_files,
    enumerate_profile_files,
    load_manifest,
    save_manifest,
)
from lib.project import project_trash


def test_enumerate_profile_files_includes_top_md_and_claude_tree(
    tmp_path: Path,
) -> None:
    profile = tmp_path / "profile"
    (profile / ".agents" / "skills" / "demo").mkdir(parents=True)
    (profile / ".agents" / "skills" / "demo" / "SKILL.md").write_text("x")
    (profile / "AGENTS.md").write_text("top")

    files = enumerate_profile_files(profile)
    assert files == {"AGENTS.md", ".agents/skills/demo/SKILL.md"}


def test_enumerate_profile_files_empty_when_missing_roots(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    assert enumerate_profile_files(profile) == set()


def test_enumerate_profile_files_includes_claude_variants(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "AGENTS.narration.md").write_text("n")
    (profile / "AGENTS.drama.md").write_text("d")

    files = enumerate_profile_files(profile)
    assert files == {"AGENTS.narration.md", "AGENTS.drama.md"}


def test_enumerate_profile_files_ignores_unrelated_top_files(tmp_path: Path) -> None:
    """与 enumerate_dest_files 对称：源端只收 CLAUDE 家族，避免顶层加新文件
    时把目标当作 d_exists=False 误判进 tombstone 分支。"""
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "AGENTS.md").write_text("top")
    (profile / "README.md").write_text("noise")
    (profile / "CHANGELOG.md").write_text("noise")
    (profile / "foo.narration.md").write_text("noise variant")

    files = enumerate_profile_files(profile)
    assert files == {"AGENTS.md"}


def test_enumerate_dest_files_skips_manifest_self_and_lock(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    (project / ".agents").mkdir(parents=True)
    (project / ".agents" / "skill.md").write_text("x")
    (project / "AGENTS.md").write_text("top")
    (project / MANIFEST_FILENAME).write_text("{}")
    (project / LOCK_FILENAME).write_text("")

    files = enumerate_dest_files(project)
    assert files == {"AGENTS.md", ".agents/skill.md"}
    assert MANIFEST_FILENAME not in files
    assert LOCK_FILENAME not in files


def test_enumerate_files_uses_posix_separator(tmp_path: Path) -> None:
    """跨平台共享 docker volume 时 manifest key 不能用反斜杠。"""
    profile = tmp_path / "profile"
    (profile / ".agents" / "skills" / "a" / "b").mkdir(parents=True)
    (profile / ".agents" / "skills" / "a" / "b" / "c.md").write_text("x")

    files = enumerate_profile_files(profile)
    assert ".agents/skills/a/b/c.md" in files
    for rel in files:
        assert "\\" not in rel


def test_manifest_normalized_bytes_deterministic_sort_keys(tmp_path: Path) -> None:
    """同一份 manifest 多次序列化字节相等。"""
    m1 = Manifest.empty()
    m1.entries["b.md"] = {"sha256": "bb", "size": 2, "source": "profile"}
    m1.entries["a.md"] = {"sha256": "aa", "size": 1, "source": "profile"}

    m2 = Manifest.empty()
    m2.entries["a.md"] = {"sha256": "aa", "size": 1, "source": "profile"}
    m2.entries["b.md"] = {"sha256": "bb", "size": 2, "source": "profile"}

    assert m1.normalized_bytes() == m2.normalized_bytes()
    text = m1.normalized_bytes().decode("utf-8")
    assert text.index('"a.md"') < text.index('"b.md"')


def test_manifest_no_top_level_synced_at_field() -> None:
    """schema 健康度：顶层不能有 synced_at（避免每次启动重写 + git diff 污染）。"""
    m = Manifest.empty()
    data = json.loads(m.normalized_bytes())
    assert "synced_at" not in data


def test_manifest_entries_no_per_entry_synced_at_field() -> None:
    """entry 内也不能有 synced_at（同上）。tombstone 的 deleted_at 是写一次稳定值，不算。"""
    m = Manifest.empty()
    m.entries["x"] = {"sha256": "h", "size": 1, "source": "profile"}
    data = json.loads(m.normalized_bytes())
    assert "synced_at" not in data["entries"]["x"]


def test_manifest_profile_id_present(tmp_path: Path) -> None:
    m = Manifest.empty()
    data = json.loads(m.normalized_bytes())
    assert data["profile_id"] == EXPECTED_PROFILE_ID


def test_load_manifest_missing_returns_none(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    assert load_manifest(project) is None


def test_load_manifest_corrupt_returns_none(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    (project / MANIFEST_FILENAME).write_text("{not json")
    assert load_manifest(project) is None


def test_load_manifest_schema_version_mismatch_returns_none(tmp_path: Path) -> None:
    """未来 schema 演进时硬升级路径：版本不匹配 → reset。"""
    project = tmp_path / "proj"
    project.mkdir()
    payload = {
        "schema_version": MANIFEST_SCHEMA_VERSION + 99,
        "profile_id": EXPECTED_PROFILE_ID,
        "entries": {},
    }
    (project / MANIFEST_FILENAME).write_text(json.dumps(payload))
    assert load_manifest(project) is None


def test_load_manifest_profile_id_mismatch_returns_none(tmp_path: Path) -> None:
    """换 profile = 换源 = 等价 reset。"""
    project = tmp_path / "proj"
    project.mkdir()
    payload = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "profile_id": "other/foo",
        "entries": {},
    }
    (project / MANIFEST_FILENAME).write_text(json.dumps(payload))
    assert load_manifest(project) is None


def test_load_manifest_roundtrip_returns_raw_bytes(tmp_path: Path) -> None:
    """load 返回 (manifest, raw_bytes) tuple，raw 用于写前比对。"""
    project = tmp_path / "proj"
    project.mkdir()
    m = Manifest.empty()
    m.entries["x"] = {"sha256": "h", "size": 1, "source": "profile"}
    save_manifest(project, m)

    loaded = load_manifest(project)
    assert loaded is not None
    loaded_m, raw = loaded
    assert loaded_m.entries == m.entries
    assert raw == m.normalized_bytes()


def test_save_manifest_atomic_via_tmp_then_rename(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    m = Manifest.empty()
    save_manifest(project, m)
    assert (project / MANIFEST_FILENAME).exists()
    assert not (project / (MANIFEST_FILENAME + ".tmp")).exists()


def test_save_manifest_skips_write_when_unchanged(tmp_path: Path) -> None:
    """写前比对：盘上字节等于新规范化字节 → 跳过原子写。"""
    project = tmp_path / "proj"
    project.mkdir()
    m = Manifest.empty()
    save_manifest(project, m)
    raw = (project / MANIFEST_FILENAME).read_bytes()

    wrote = save_manifest(project, m, original_bytes=raw)
    assert wrote is False


def test_save_manifest_writes_when_changed(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    m = Manifest.empty()
    save_manifest(project, m)
    raw = (project / MANIFEST_FILENAME).read_bytes()

    m.entries["new.md"] = {"sha256": "h", "size": 1, "source": "profile"}
    wrote = save_manifest(project, m, original_bytes=raw)
    assert wrote is True
    new_raw = (project / MANIFEST_FILENAME).read_bytes()
    assert new_raw != raw


def test_save_manifest_first_write_no_original_bytes(tmp_path: Path) -> None:
    """首次迁移分支：manifest 新建，无 original_bytes → 必须落盘。"""
    project = tmp_path / "proj"
    project.mkdir()
    m = Manifest.empty()
    wrote = save_manifest(project, m, original_bytes=None)
    assert wrote is True
    assert (project / MANIFEST_FILENAME).exists()


def test_load_manifest_entries_not_dict_returns_none(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    payload = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "profile_id": EXPECTED_PROFILE_ID,
        "entries": ["not", "a", "dict"],
    }
    (project / MANIFEST_FILENAME).write_text(json.dumps(payload))
    assert load_manifest(project) is None


@pytest.mark.parametrize("garbage", ["null", "[]", '"string"', "42"])
def test_load_manifest_top_level_not_object_returns_none(tmp_path: Path, garbage: str) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    (project / MANIFEST_FILENAME).write_text(garbage)
    assert load_manifest(project) is None


@pytest.mark.parametrize(
    "bad_entry",
    [
        "string-not-dict",
        42,
        ["list"],
        None,
    ],
)
def test_load_manifest_entry_not_dict_returns_none(tmp_path: Path, bad_entry) -> None:
    """entry value 非 dict → 当作损坏走 reset，而不是让 _apply_decision 撞 AttributeError。"""
    project = tmp_path / "proj"
    project.mkdir()
    payload = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "profile_id": EXPECTED_PROFILE_ID,
        "entries": {".agents/x.md": bad_entry},
    }
    (project / MANIFEST_FILENAME).write_text(json.dumps(payload))
    assert load_manifest(project) is None


def test_load_manifest_entry_unknown_source_returns_none(tmp_path: Path) -> None:
    """未知 ``source`` 值 → reset，避免静默忽略漂移到第三类状态。"""
    project = tmp_path / "proj"
    project.mkdir()
    payload = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "profile_id": EXPECTED_PROFILE_ID,
        "entries": {".agents/x.md": {"source": "alien", "sha256": "abc"}},
    }
    (project / MANIFEST_FILENAME).write_text(json.dumps(payload))
    assert load_manifest(project) is None


def test_load_manifest_profile_entry_without_sha_returns_none(tmp_path: Path) -> None:
    """source=profile 但缺 sha256 → 当作损坏走 reset。"""
    project = tmp_path / "proj"
    project.mkdir()
    payload = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "profile_id": EXPECTED_PROFILE_ID,
        "entries": {".agents/x.md": {"source": "profile"}},
    }
    (project / MANIFEST_FILENAME).write_text(json.dumps(payload))
    assert load_manifest(project) is None


def test_load_manifest_permission_error_propagates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PermissionError / 其他 OSError 必须向上抛，不能被吞成 None 触发破坏性 reset。

    场景：磁盘暂时性 I/O 故障 / 文件被其他进程锁 / 权限被改坏。这些都不应升级成
    "manifest 缺失 → 全量重置 .claude/AGENTS.md"。
    """
    project = tmp_path / "proj"
    project.mkdir()
    (project / MANIFEST_FILENAME).write_text("{}")

    from pathlib import Path as _PathCls

    original_read_bytes = _PathCls.read_bytes

    def _raise(self):
        if self.name == MANIFEST_FILENAME:
            raise PermissionError(13, "denied", str(self))
        return original_read_bytes(self)

    monkeypatch.setattr(_PathCls, "read_bytes", _raise)
    with pytest.raises(PermissionError):
        load_manifest(project)


@pytest.mark.parametrize(
    "evil",
    [
        "../escape",
        ".agents/../../etc/passwd",
        "/etc/passwd",
        MANIFEST_FILENAME,
        LOCK_FILENAME,
        "",
    ],
)
def test_normalize_rel_path_rejects_traversal_and_self(evil: str) -> None:
    """绝对路径 / `..` / manifest 自身 / 空串都必须拒。"""
    with pytest.raises(ValueError, match="profile sync"):
        _normalize_profile_rel_path(evil)


@pytest.mark.parametrize("bad", [None, 42, [], {}])
def test_normalize_rel_path_rejects_non_string(bad) -> None:
    """非 str 输入直接拒，避免下游撞 TypeError。"""
    with pytest.raises(ValueError, match="profile sync"):
        _normalize_profile_rel_path(bad)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (".agents/skills/demo/SKILL.md", ".agents/skills/demo/SKILL.md"),
        ("a//b", "a/b"),
        ("a/./b", "a/b"),
    ],
)
def test_normalize_rel_path_accepts_and_canonicalizes(raw: str, expected: str) -> None:
    """合法相对路径直接返回 POSIX 形式；pathlib 自带的规范化（折叠 ``//``、剥 ``.``）足够。

    特别覆盖 CodeRabbit 二轮建议的 ``a//b`` 用例：经 PurePosixPath 折叠后 parts 不含
    空段，所以 ``_normalize_profile_rel_path`` 中的 ``..`` 检查不会被空段触发，
    该路径被视为合法 → 这一行为证明早前的 ``part == ""`` 检查是 unreachable。
    """
    assert _normalize_profile_rel_path(raw) == expected


def test_profile_misconfigured_error_is_runtime_error() -> None:
    """与 ProfileMissingError / ProfileEmptyError 同层级，都是部署级错误。"""
    from lib.agent.profile_manifest import ProfileMisconfiguredError

    assert issubclass(ProfileMisconfiguredError, RuntimeError)


def test_valid_content_modes_constant() -> None:
    from lib.agent.profile_manifest import VALID_CONTENT_MODES

    assert frozenset({"narration", "drama", "ad"}) == VALID_CONTENT_MODES


def _make_profile(tmp_path: Path) -> Path:
    """构造典型 profile：通用文件 + narration/drama/ad 变体配对。"""
    profile = tmp_path / "profile"
    (profile / ".agents" / "skills" / "video-workflow").mkdir(parents=True)
    (profile / ".agents" / "agents").mkdir(parents=True)
    (profile / ".agents" / "agents" / "review-images.md").write_text("common")
    (profile / "AGENTS.narration.md").write_text("narration top")
    (profile / "AGENTS.drama.md").write_text("drama top")
    (profile / "AGENTS.ad.md").write_text("ad top")
    (profile / ".agents" / "skills" / "video-workflow" / "SKILL.narration.md").write_text("nar skill")
    (profile / ".agents" / "skills" / "video-workflow" / "SKILL.drama.md").write_text("dra skill")
    (profile / ".agents" / "skills" / "video-workflow" / "SKILL.ad.md").write_text("ad skill")
    return profile


def test_resolve_for_narration_picks_narration_variants(tmp_path: Path) -> None:
    from lib.agent.profile_manifest import resolve_profile_files_for_mode

    profile = _make_profile(tmp_path)
    mapping = resolve_profile_files_for_mode(profile, "narration")

    assert mapping == {
        "AGENTS.md": "AGENTS.narration.md",
        ".agents/agents/review-images.md": ".agents/agents/review-images.md",
        ".agents/skills/video-workflow/SKILL.md": ".agents/skills/video-workflow/SKILL.narration.md",
    }


def test_resolve_for_drama_picks_drama_variants(tmp_path: Path) -> None:
    from lib.agent.profile_manifest import resolve_profile_files_for_mode

    profile = _make_profile(tmp_path)
    mapping = resolve_profile_files_for_mode(profile, "drama")

    assert mapping[".agents/skills/video-workflow/SKILL.md"] == ".agents/skills/video-workflow/SKILL.drama.md"
    assert mapping["AGENTS.md"] == "AGENTS.drama.md"


def test_resolve_for_ad_picks_ad_variants(tmp_path: Path) -> None:
    from lib.agent.profile_manifest import resolve_profile_files_for_mode

    profile = _make_profile(tmp_path)
    mapping = resolve_profile_files_for_mode(profile, "ad")

    assert mapping["AGENTS.md"] == "AGENTS.ad.md"
    assert mapping[".agents/skills/video-workflow/SKILL.md"] == ".agents/skills/video-workflow/SKILL.ad.md"


def test_repo_profile_resolves_for_every_content_mode() -> None:
    """仓库内置 profile 的变体配对必须覆盖全部 content_mode——任一模式建项目都能物化。"""
    from lib.agent.profile_manifest import VALID_CONTENT_MODES, resolve_profile_files_for_mode

    repo_profile = Path(__file__).resolve().parents[4] / "agent_runtime_profile"
    for mode in sorted(VALID_CONTENT_MODES):
        mapping = resolve_profile_files_for_mode(repo_profile, mode)
        assert mapping["AGENTS.md"] == f"AGENTS.{mode}.md"
        assert mapping[".agents/skills/video-workflow/SKILL.md"] == ".agents/skills/video-workflow/SKILL.md"


def test_sync_ad_project_writes_ad_variant(tmp_path: Path) -> None:
    from lib.agent.profile_manifest import sync_profile_to_project

    profile = _make_profile(tmp_path)
    project = tmp_path / "proj_root_ad"
    project.mkdir(parents=True)

    sync_profile_to_project(profile, project, content_mode="ad")

    assert (project / "AGENTS.md").read_text() == "ad top"
    assert (project / ".agents" / "skills" / "video-workflow" / "SKILL.md").read_text() == "ad skill"
    assert not (project / "AGENTS.ad.md").exists()


def test_resolve_unpaired_variant_raises(tmp_path: Path) -> None:
    """只有 narration 变体没有 drama 变体 → ProfileMisconfiguredError。"""
    from lib.agent.profile_manifest import ProfileMisconfiguredError, resolve_profile_files_for_mode

    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "AGENTS.narration.md").write_text("only narration")

    with pytest.raises(ProfileMisconfiguredError, match="missing variant"):
        resolve_profile_files_for_mode(profile, "narration")


def test_resolve_common_plus_variant_collision_raises(tmp_path: Path) -> None:
    """同一 logical_rel 既有通用文件又有变体 → ProfileMisconfiguredError。"""
    from lib.agent.profile_manifest import ProfileMisconfiguredError, resolve_profile_files_for_mode

    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "AGENTS.md").write_text("common")
    (profile / "AGENTS.narration.md").write_text("variant")
    (profile / "AGENTS.drama.md").write_text("variant")

    with pytest.raises(ProfileMisconfiguredError, match=r"common.*variant"):
        resolve_profile_files_for_mode(profile, "narration")


def test_resolve_invalid_mode_raises(tmp_path: Path) -> None:
    from lib.agent.profile_manifest import resolve_profile_files_for_mode

    profile = _make_profile(tmp_path)
    with pytest.raises(ValueError, match="content_mode"):
        resolve_profile_files_for_mode(profile, "reference_video")


def test_resolve_double_dot_filename_not_treated_as_variant(tmp_path: Path) -> None:
    """`foo.narration.bar.md` 不认作变体（只识别最后一段 stem）。"""
    from lib.agent.profile_manifest import resolve_profile_files_for_mode

    profile = tmp_path / "profile"
    (profile / ".agents").mkdir(parents=True)
    (profile / ".agents" / "weird.narration.bar.md").write_text("not a variant")

    mapping = resolve_profile_files_for_mode(profile, "narration")
    assert mapping == {".agents/weird.narration.bar.md": ".agents/weird.narration.bar.md"}


def test_manifest_empty_has_none_content_mode() -> None:
    m = Manifest.empty()
    assert m.content_mode is None


def test_manifest_serialize_omits_none_content_mode() -> None:
    """None content_mode 不出现在 JSON 中，保持向后兼容紧凑形态。"""
    m = Manifest.empty()
    data = json.loads(m.normalized_bytes().decode("utf-8"))
    assert "content_mode" not in data


def test_manifest_serialize_includes_set_content_mode() -> None:
    m = Manifest(
        schema_version=MANIFEST_SCHEMA_VERSION,
        profile_id=EXPECTED_PROFILE_ID,
        content_mode="narration",
        entries={},
    )
    data = json.loads(m.normalized_bytes().decode("utf-8"))
    assert data["content_mode"] == "narration"


def test_load_manifest_legacy_no_content_mode_field(tmp_path: Path) -> None:
    """老 manifest（无 content_mode 字段）→ load 成功，字段为 None。"""
    legacy = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "profile_id": EXPECTED_PROFILE_ID,
        "entries": {},
    }
    (tmp_path / MANIFEST_FILENAME).write_text(json.dumps(legacy))
    loaded = load_manifest(tmp_path)
    assert loaded is not None
    manifest, _raw = loaded
    assert manifest.content_mode is None


def test_load_manifest_new_with_content_mode(tmp_path: Path) -> None:
    payload = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "profile_id": EXPECTED_PROFILE_ID,
        "content_mode": "drama",
        "entries": {},
    }
    (tmp_path / MANIFEST_FILENAME).write_text(json.dumps(payload))
    loaded = load_manifest(tmp_path)
    assert loaded is not None
    manifest, _raw = loaded
    assert manifest.content_mode == "drama"


def test_load_manifest_invalid_content_mode_returns_none(tmp_path: Path) -> None:
    """content_mode 字段存在但值非法 → 视为损坏，触发 reset。"""
    payload = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "profile_id": EXPECTED_PROFILE_ID,
        "content_mode": "garbage",
        "entries": {},
    }
    (tmp_path / MANIFEST_FILENAME).write_text(json.dumps(payload))
    assert load_manifest(tmp_path) is None


def _fresh_project(tmp_path: Path, name: str = "proj") -> Path:
    d = tmp_path / name
    d.mkdir(parents=True)
    return d


def test_sync_narration_project_writes_narration_variant(tmp_path: Path) -> None:
    from lib.agent.profile_manifest import sync_profile_to_project

    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path / "proj_root")

    sync_profile_to_project(profile, project, content_mode="narration")

    assert (project / "AGENTS.md").read_text() == "narration top"
    assert (project / ".agents" / "skills" / "video-workflow" / "SKILL.md").read_text() == "nar skill"
    assert not (project / "AGENTS.narration.md").exists()
    assert not (project / "AGENTS.drama.md").exists()


def test_sync_drama_project_writes_drama_variant(tmp_path: Path) -> None:
    from lib.agent.profile_manifest import sync_profile_to_project

    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path / "proj_root")

    sync_profile_to_project(profile, project, content_mode="drama")
    assert (project / "AGENTS.md").read_text() == "drama top"


def test_sync_writes_manifest_content_mode(tmp_path: Path) -> None:
    from lib.agent.profile_manifest import sync_profile_to_project

    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path / "proj_root")

    sync_profile_to_project(profile, project, content_mode="narration")
    manifest_data = json.loads((project / MANIFEST_FILENAME).read_text())
    assert manifest_data["content_mode"] == "narration"


def test_sync_mode_mismatch_triggers_reset(tmp_path: Path) -> None:
    """已有 manifest 标记 narration，下次 sync 传 drama → reset 路径覆盖 dest。"""
    from lib.agent.profile_manifest import sync_profile_to_project

    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path / "proj_root")

    sync_profile_to_project(profile, project, content_mode="narration")
    assert (project / "AGENTS.md").read_text() == "narration top"

    sync_profile_to_project(profile, project, content_mode="drama")
    assert (project / "AGENTS.md").read_text() == "drama top"


def test_sync_legacy_manifest_migrates_without_reset(tmp_path: Path) -> None:
    """老 manifest（无 content_mode）+ 未改的 AGENTS.md → 决策 #4 升级 + 写入 mode。"""
    from lib.agent.profile_manifest import sync_profile_to_project

    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path / "proj_root")
    sync_profile_to_project(profile, project, content_mode="narration")
    manifest_path = project / MANIFEST_FILENAME
    data = json.loads(manifest_path.read_text())
    data.pop("content_mode", None)
    manifest_path.write_text(json.dumps(data, indent=2, sort_keys=True))
    sync_profile_to_project(profile, project, content_mode="narration")
    after = json.loads(manifest_path.read_text())
    assert after["content_mode"] == "narration"
    assert (project / "AGENTS.md").read_text() == "narration top"


def test_sync_invalid_mode_raises(tmp_path: Path) -> None:
    from lib.agent.profile_manifest import sync_profile_to_project

    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path / "proj_root")
    with pytest.raises(ValueError, match="content_mode"):
        sync_profile_to_project(profile, project, content_mode="reference_video")


def test_force_resync_picks_correct_variant(tmp_path: Path) -> None:
    """传逻辑路径 'AGENTS.md'，按 mode 选对应变体源文件。"""
    from lib.agent.profile_manifest import force_resync_profile, sync_profile_to_project

    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path / "proj_root")
    sync_profile_to_project(profile, project, content_mode="narration")

    (project / "AGENTS.md").write_text("user-edited")

    force_resync_profile(profile, project, content_mode="narration", paths=["AGENTS.md"])
    assert (project / "AGENTS.md").read_text() == "narration top"


def test_force_resync_full_uses_mapping(tmp_path: Path) -> None:
    """paths=None 全量恢复时也走变体投影。"""
    from lib.agent.profile_manifest import force_resync_profile

    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path / "proj_root")
    force_resync_profile(profile, project, content_mode="drama")
    assert (project / "AGENTS.md").read_text() == "drama top"


@pytest.mark.parametrize("mode", ["narration", "drama", "ad"])
def test_variants_to_common_upgrade_preserves_modified_legacy_files_and_reports_them(tmp_path: Path, mode: str) -> None:
    from lib.agent.profile_manifest import get_profile_status, sync_profile_to_project

    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path / "proj_root")
    sync_profile_to_project(profile, project, content_mode=mode)
    old_agent = project / ".agents" / "agents" / "review-images.md"
    old_agent.write_text("user customized legacy agent", encoding="utf-8")

    for path in profile.glob("AGENTS.*.md"):
        path.unlink()
    workflow = profile / ".agents" / "skills" / "video-workflow"
    for path in workflow.glob("SKILL.*.md"):
        path.unlink()
    (profile / "AGENTS.md").write_text("common top", encoding="utf-8")
    (workflow / "SKILL.md").write_text("common skill", encoding="utf-8")
    (profile / ".agents" / "agents" / "review-images.md").unlink()
    references = profile / ".agents" / "references"
    references.mkdir()
    for variant in ("narration", "drama", "ad"):
        (references / f"workflow-mode.{variant}.md").write_text(variant, encoding="utf-8")

    sync_profile_to_project(profile, project, content_mode=mode)

    assert (project / "AGENTS.md").read_text(encoding="utf-8") == "common top"
    assert (project / ".agents" / "skills" / "video-workflow" / "SKILL.md").read_text(
        encoding="utf-8"
    ) == "common skill"
    assert (project / ".agents" / "references" / "workflow-mode.md").read_text(encoding="utf-8") == mode
    assert old_agent.read_text(encoding="utf-8") == "user customized legacy agent"
    assert get_profile_status(profile, project, content_mode=mode) == {
        "customized": True,
        "customized_files": [".agents/agents/review-images.md"],
    }


def test_full_force_reset_discards_all_customized_files_and_restores_builtin(tmp_path: Path) -> None:
    from lib.agent.profile_manifest import force_resync_profile, get_profile_status, sync_profile_to_project

    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path / "proj_root")
    sync_profile_to_project(profile, project, content_mode="narration")
    (project / "AGENTS.md").write_text("custom", encoding="utf-8")
    user_only = project / ".agents" / "skills" / "private" / "SKILL.md"
    user_only.parent.mkdir(parents=True)
    user_only.write_text("private", encoding="utf-8")
    assert get_profile_status(profile, project, content_mode="narration") == {
        "customized": True,
        "customized_files": [".agents/skills/private/SKILL.md", "AGENTS.md"],
    }

    force_resync_profile(profile, project, content_mode="narration")

    assert (project / "AGENTS.md").read_text(encoding="utf-8") == "narration top"
    assert not user_only.exists()
    assert get_profile_status(profile, project, content_mode="narration") == {
        "customized": False,
        "customized_files": [],
    }
    [record] = project_trash.list_records(project)
    assert record.files == (".agents/skills/private/SKILL.md", "AGENTS.md")
    project_trash.restore(project, record.id)
    assert user_only.read_text(encoding="utf-8") == "private"
    assert (project / "AGENTS (1).md").read_text(encoding="utf-8") == "custom"


def test_profile_reset_preserves_project_private_area(tmp_path: Path) -> None:
    from lib.agent.profile_manifest import force_resync_profile

    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path / "proj_root")
    memory = project / ".arcreel" / "memory" / "MEMORY.md"
    memory.parent.mkdir(parents=True)
    memory.write_text("keep", encoding="utf-8")

    assert ".arcreel/memory/MEMORY.md" not in enumerate_dest_files(project)

    force_resync_profile(profile, project, content_mode="narration")

    assert memory.read_text(encoding="utf-8") == "keep"


def test_profile_status_reports_user_deletion_before_next_sync(tmp_path: Path) -> None:
    from lib.agent.profile_manifest import get_profile_status, sync_profile_to_project

    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path / "proj_root")
    sync_profile_to_project(profile, project, content_mode="narration")
    (project / "AGENTS.md").unlink()

    assert get_profile_status(profile, project, content_mode="narration") == {
        "customized": True,
        "customized_files": ["AGENTS.md"],
    }


def test_profile_status_reports_newly_projected_file_missing_from_manifest(tmp_path: Path) -> None:
    from lib.agent.profile_manifest import get_profile_status, sync_profile_to_project

    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path / "proj_root")
    sync_profile_to_project(profile, project, content_mode="narration")
    (profile / ".agents" / "agents" / "new.md").write_text("new built-in", encoding="utf-8")

    assert get_profile_status(profile, project, content_mode="narration") == {
        "customized": True,
        "customized_files": [".agents/agents/new.md"],
    }


@pytest.mark.parametrize("manifest_payload", [None, "{invalid"])
def test_profile_status_reports_missing_builtins_without_trusted_manifest(
    tmp_path: Path, manifest_payload: str | None
) -> None:
    from lib.agent.profile_manifest import get_profile_status

    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path / "proj_root")
    if manifest_payload is not None:
        (project / MANIFEST_FILENAME).write_text(manifest_payload, encoding="utf-8")

    assert get_profile_status(profile, project, content_mode="narration") == {
        "customized": True,
        "customized_files": [
            ".agents/agents/review-images.md",
            ".agents/skills/video-workflow/SKILL.md",
            "AGENTS.md",
        ],
    }


def test_profile_status_reports_nested_directory_symlink(tmp_path: Path) -> None:
    from lib.agent.profile_manifest import get_profile_status, sync_profile_to_project

    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path / "proj_root")
    sync_profile_to_project(profile, project, content_mode="narration")
    outside = tmp_path / "outside"
    outside.mkdir()
    custom = project / ".agents" / "skills" / "custom"
    custom.symlink_to(outside, target_is_directory=True)

    assert get_profile_status(profile, project, content_mode="narration") == {
        "customized": True,
        "customized_files": [".agents/skills/custom"],
    }


def test_profile_status_rejects_symlinked_profile_tree(tmp_path: Path) -> None:
    from lib.agent.profile_manifest import get_profile_status

    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path / "proj_root")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("secret", encoding="utf-8")
    (project / ".agents").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="profile tree is a symlink"):
        get_profile_status(profile, project, content_mode="narration")


def test_force_resync_invalid_mode_raises(tmp_path: Path) -> None:
    from lib.agent.profile_manifest import force_resync_profile

    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path / "proj_root")
    with pytest.raises(ValueError, match="content_mode"):
        force_resync_profile(profile, project, content_mode="bad")


def _setup_pm_with_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple:
    """构造 ProjectManager + 指向 _make_profile 生成的 profile 目录。"""
    from lib.project import agent_profile_sync
    from lib.project import project_manager as pm_module

    profile = _make_profile(tmp_path)
    monkeypatch.setattr(agent_profile_sync, "agent_profile_dir", lambda: profile)
    pm = pm_module.ProjectManager(data_root=str(tmp_path / "projects"))
    return pm, profile


def test_create_project_with_drama_mode_materializes_drama_variant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pm, _ = _setup_pm_with_profile(tmp_path, monkeypatch)
    project_dir = pm.create_project("demo", content_mode="drama")
    assert (project_dir / "AGENTS.md").read_text() == "drama top"
    assert (project_dir / ".agents" / "skills" / "video-workflow" / "SKILL.md").read_text() == "dra skill"


def test_create_project_default_is_narration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """老 caller 不传 content_mode → 默认 narration（与产品默认一致）。"""
    pm, _ = _setup_pm_with_profile(tmp_path, monkeypatch)
    project_dir = pm.create_project("demo")
    assert (project_dir / "AGENTS.md").read_text() == "narration top"


from lib.project.project_migration_failure import UnsupportedProjectSchemaError
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION


def test_sync_agent_profile_reads_content_mode_from_project_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pm, _ = _setup_pm_with_profile(tmp_path, monkeypatch)
    project_dir = pm.create_project("demo", content_mode="narration")
    pj_path = project_dir / "project.json"
    pj_path.write_text(
        json.dumps({"schema_version": CURRENT_PROJECT_SCHEMA_VERSION, "title": "demo", "content_mode": "drama"})
    )
    pm.sync_agent_profile(project_dir)
    assert (project_dir / "AGENTS.md").read_text() == "drama top"


def test_sync_agent_profile_missing_mode_fallback_narration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    pm, _ = _setup_pm_with_profile(tmp_path, monkeypatch)
    project_dir = pm.create_project("demo", content_mode="narration")
    pj_path = project_dir / "project.json"
    pj_path.write_text(json.dumps({"schema_version": CURRENT_PROJECT_SCHEMA_VERSION, "title": "demo"}))
    pm.sync_agent_profile(project_dir)
    assert (project_dir / "AGENTS.md").read_text() == "narration top"


def test_sync_agent_profile_invalid_mode_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pm, _ = _setup_pm_with_profile(tmp_path, monkeypatch)
    project_dir = pm.create_project("demo", content_mode="narration")
    pj_path = project_dir / "project.json"
    pj_path.write_text(
        json.dumps({"schema_version": CURRENT_PROJECT_SCHEMA_VERSION, "title": "demo", "content_mode": "garbage"})
    )
    with pytest.raises(ValueError, match="content_mode"):
        pm.sync_agent_profile(project_dir)


def test_sync_agent_profile_corrupt_json_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """project.json 损坏 → raise，避免 drama 项目被静默回退到 narration 触发
    destructive reset 错切回说书变体。"""
    pm, _ = _setup_pm_with_profile(tmp_path, monkeypatch)
    project_dir = pm.create_project("demo", content_mode="drama")
    (project_dir / "project.json").write_text("{not json")
    with pytest.raises(UnsupportedProjectSchemaError):
        pm.sync_agent_profile(project_dir)
    assert (project_dir / "AGENTS.md").read_text() == "drama top"


def test_sync_and_force_resync_profile_refuse_incompatible_schema_without_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pm, _ = _setup_pm_with_profile(tmp_path, monkeypatch)
    legacy_dir = pm.projects_dir / "legacy-v21"
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "project.json").write_text(json.dumps({"schema_version": 21, "content_mode": "narration"}))

    with pytest.raises(UnsupportedProjectSchemaError):
        pm.sync_agent_profile(legacy_dir)
    with pytest.raises(UnsupportedProjectSchemaError):
        pm.force_resync_profile(legacy_dir)

    assert sorted(p.name for p in legacy_dir.iterdir()) == ["project.json"]


def test_sync_all_agent_profiles_isolates_corrupt_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """一个项目的 project.json 损坏 → failed_projects++，其它项目正常 sync，
    损坏项目的 manifest 不被错误切回 narration（不触发破坏性 reset）。"""
    pm, _ = _setup_pm_with_profile(tmp_path, monkeypatch)
    pm.create_project("good", content_mode="narration")
    bad_dir = pm.create_project("bad", content_mode="drama")
    (bad_dir / "project.json").write_text("{not json")

    stats = pm.sync_all_agent_profiles()
    assert stats.get("aborted") is not True
    assert stats["failed_projects"] == 1
    assert (pm.projects_dir / "good" / "AGENTS.md").read_text() == "narration top"
    assert (bad_dir / "AGENTS.md").read_text() == "drama top"


def test_sync_all_agent_profiles_per_project_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pm, _ = _setup_pm_with_profile(tmp_path, monkeypatch)
    pm.create_project("a", content_mode="narration")
    pm.create_project("b", content_mode="drama")
    stats = pm.sync_all_agent_profiles()
    assert stats.get("aborted") is not True
    assert (pm.projects_dir / "a" / "AGENTS.md").read_text() == "narration top"
    assert (pm.projects_dir / "b" / "AGENTS.md").read_text() == "drama top"
