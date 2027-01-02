import hashlib
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from lib.artifacts.artifact_manifest import (
    HASH_ALGORITHM,
    LOCK_FILENAME,
    MANIFEST_FILENAME,
    ArtifactBasis,
    ArtifactKey,
    ArtifactManifest,
    ArtifactManifestEntry,
    ArtifactManifestError,
    ArtifactRegistrationError,
    ArtifactStatus,
    ManifestReadCache,
    ProjectArtifactManifestAdapter,
    bind_manifest_read_cache,
)
from tests.integration.lib.manifest_parse_support import count_manifest_parses


def test_project_adapter_persists_deterministic_utf8_and_skips_unchanged_write(tmp_path: Path) -> None:
    project = tmp_path / "project"
    artifact = project / "scripts" / "第一集.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_text('{"标题":"雪夜"}', encoding="utf-8")
    key = ArtifactKey.episode_script(1)
    basis = ArtifactBasis.build("test/script", kind_version=1, inputs={"标题": "雪夜"})
    manifest = ArtifactManifest(ProjectArtifactManifestAdapter(project))
    manifest_path = project / MANIFEST_FILENAME

    assert manifest.compare(key, artifact_path="scripts/第一集.json", basis=basis).status is ArtifactStatus.MISSING
    assert not manifest_path.exists()
    assert manifest.register(key, artifact_path="scripts/第一集.json", basis=basis)
    first_bytes = manifest_path.read_bytes()
    first_mtime = manifest_path.stat().st_mtime_ns
    assert not manifest.register(key, artifact_path="scripts/第一集.json", basis=basis)

    assert manifest_path.read_bytes() == first_bytes
    assert manifest_path.stat().st_mtime_ns == first_mtime
    assert b"\xe7\xac\xac\xe4\xb8\x80\xe9\x9b\x86" in first_bytes
    assert json.loads(first_bytes) == {
        "entries": {
            key.encode(): {
                "artifact_path": "scripts/第一集.json",
                "basis_digest": basis.digest,
            }
        },
        "hash_algorithm": "sha256-v1",
        "schema_version": 1,
    }
    reloaded = ArtifactManifest(ProjectArtifactManifestAdapter(project))
    assert reloaded.compare(key, artifact_path="scripts/第一集.json", basis=basis).status is ArtifactStatus.CURRENT


def test_project_adapter_replaces_the_complete_target_state_atomically(tmp_path: Path) -> None:
    project = tmp_path / "project"
    (project / "characters").mkdir(parents=True)
    (project / "characters" / "Alice.png").write_bytes(b"alice")
    (project / "scenes").mkdir()
    (project / "scenes" / "Cafe.png").write_bytes(b"cafe")
    adapter = ProjectArtifactManifestAdapter(project)
    old_key = ArtifactKey.asset_sheet("character", "Alice")
    adapter.put_entry(
        old_key,
        ArtifactManifestEntry(
            artifact_path="characters/Alice.png",
            basis_digest=ArtifactBasis.build("old", kind_version=1, inputs={}).digest,
        ),
    )
    target_key = ArtifactKey.asset_sheet("scene", "Cafe")
    target_entry = ArtifactManifestEntry(
        artifact_path="scenes/Cafe.png",
        basis_digest=ArtifactBasis.build("new", kind_version=1, inputs={}).digest,
    )

    assert adapter.replace_entries_atomically({target_key: target_entry}) is True
    assert adapter.get_entry(old_key) is None
    assert adapter.get_entry(target_key) == target_entry

    manifest_path = project / MANIFEST_FILENAME
    before = (manifest_path.read_bytes(), manifest_path.stat().st_mtime_ns)
    assert adapter.replace_entries_atomically({target_key: target_entry}) is False
    assert (manifest_path.read_bytes(), manifest_path.stat().st_mtime_ns) == before


@pytest.mark.parametrize(
    ("first_path", "second_path"),
    [
        ("videos/scene_E1S01.mp4", "videos/scene_E1S01.mp4"),
        ("videos/scene_E1S01.mp4", "videos/scene_e1s01.mp4"),
        ("videos/é.mp4", "videos/e\u0301.mp4"),
    ],
    ids=("identical", "case-alias", "unicode-alias"),
)
def test_project_adapter_rejects_manifest_snapshot_with_duplicate_path_ownership(
    tmp_path: Path,
    first_path: str,
    second_path: str,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    first_key = ArtifactKey.episode_video(1, "E1S01")
    second_key = ArtifactKey.episode_video(2, "E1S01")
    malformed = json.dumps(
        {
            "entries": {
                first_key.encode(): {
                    "artifact_path": first_path,
                    "basis_digest": ArtifactBasis.build("video", kind_version=1, inputs={"episode": 1}).digest,
                },
                second_key.encode(): {
                    "artifact_path": second_path,
                    "basis_digest": ArtifactBasis.build("video", kind_version=1, inputs={"episode": 2}).digest,
                },
            },
            "hash_algorithm": HASH_ALGORITHM,
            "schema_version": 1,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    manifest_path = project / MANIFEST_FILENAME
    manifest_path.write_bytes(malformed)
    adapter = ProjectArtifactManifestAdapter(project)

    with pytest.raises(ArtifactManifestError, match=r"formal artifact path.*multiple keys"):
        adapter.get_entry(first_key)
    with pytest.raises(ArtifactManifestError, match=r"formal artifact path.*multiple keys"):
        adapter.snapshot_entries()

    assert manifest_path.read_bytes() == malformed


def test_project_adapter_serializes_concurrent_manifest_updates(tmp_path: Path) -> None:
    project = tmp_path / "project"
    artifact_dir = project / "scripts"
    artifact_dir.mkdir(parents=True)
    basis = ArtifactBasis.build("test/script", kind_version=1, inputs={"script_plan": "same"})
    episodes = list(range(1, 17))
    for episode in episodes:
        (artifact_dir / f"episode_{episode}.json").write_text("{}", encoding="utf-8")

    def register(episode: int) -> bool:
        manifest = ArtifactManifest(ProjectArtifactManifestAdapter(project))
        return manifest.register(
            ArtifactKey.episode_script(episode),
            artifact_path=f"scripts/episode_{episode}.json",
            basis=basis,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(register, episodes))

    assert all(results)
    stored = json.loads((project / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    assert len(stored["entries"]) == len(episodes)


def _settled_clock_ns() -> int:
    """A clock long after every Manifest change: an unchanged file identity is trusted."""

    return time.time_ns() + 3600 * 1_000_000_000


def _unsettled_clock_ns() -> int:
    """A clock no later than any Manifest change: every read compares the full bytes."""

    return 0


_READ_CLOCKS = pytest.mark.parametrize(
    "clock_ns", [_unsettled_clock_ns, _settled_clock_ns], ids=("unsettled", "settled")
)


class _PinnedChangeTimeStat:
    """A stat result whose change time stays fixed, as on a coarse-timestamp filesystem."""

    def __init__(self, real: os.stat_result, changed_ns: int) -> None:
        self._real = real
        self.st_ctime_ns = changed_ns

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


def _registered_script_project(tmp_path: Path, name: str = "project") -> tuple[Path, ArtifactManifest]:
    project = tmp_path / name
    project.mkdir()
    for episode in (1, 2):
        (project / f"episode_{episode}.json").write_text("{}", encoding="utf-8")
    manifest = ArtifactManifest(ProjectArtifactManifestAdapter(project))
    assert manifest.register(
        ArtifactKey.episode_script(1),
        artifact_path="episode_1.json",
        basis=ArtifactBasis.build("test/script", kind_version=1, inputs={"revision": 1}),
    )
    return project, manifest


@_READ_CLOCKS
def test_project_adapter_reads_never_serve_a_replaced_deleted_or_corrupted_manifest(
    tmp_path: Path,
    clock_ns: Any,
) -> None:
    project, _writer = _registered_script_project(tmp_path)
    key = ArtifactKey.episode_script(1)
    reader = ProjectArtifactManifestAdapter(project, clock_ns=clock_ns)
    manifest_path = project / MANIFEST_FILENAME
    assert reader.get_entry(key) is not None

    replacement_basis = ArtifactBasis.build("test/script", kind_version=1, inputs={"revision": "external"})
    replaced = json.dumps(
        {
            "entries": {key.encode(): {"artifact_path": "episode_2.json", "basis_digest": replacement_basis.digest}},
            "hash_algorithm": HASH_ALGORITHM,
            "schema_version": 1,
        }
    ).encode("utf-8")
    staged = project / "staged-manifest.json"
    staged.write_bytes(replaced)
    staged.replace(manifest_path)
    assert reader.get_entry(key) == ArtifactManifestEntry(
        artifact_path="episode_2.json",
        basis_digest=replacement_basis.digest,
    )

    staged.write_bytes(b"{not json")
    staged.replace(manifest_path)
    with pytest.raises(ArtifactManifestError, match="not valid UTF-8 JSON"):
        reader.get_entry(key)
    comparison = ArtifactManifest(reader).compare(key, artifact_path="episode_2.json", basis=replacement_basis)
    assert comparison.status is ArtifactStatus.BLOCKED

    manifest_path.unlink()
    assert reader.get_entry(key) is None
    assert reader.snapshot_entries() == {}


@pytest.mark.parametrize(
    ("clock_ns", "sees_rewrite"),
    [(_unsettled_clock_ns, True), (_settled_clock_ns, False)],
    ids=("unsettled", "settled"),
)
def test_project_adapter_compares_bytes_until_the_manifest_has_settled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clock_ns: Any,
    sees_rewrite: bool,
) -> None:
    """A same-size in-place rewrite within one timestamp tick leaves the file identity unchanged.

    An unsettled file is still compared byte for byte, so the rewrite is seen; a
    settled identity is trusted by design, which is why the settle age must exceed
    the filesystem timestamp granularity.
    """

    project, _writer = _registered_script_project(tmp_path)
    key = ArtifactKey.episode_script(1)
    manifest_path = project / MANIFEST_FILENAME
    original_stat = manifest_path.stat()
    real_fstat = os.fstat

    def pinned_fstat(fd: int) -> Any:
        result = real_fstat(fd)
        if (result.st_dev, result.st_ino) == (original_stat.st_dev, original_stat.st_ino):
            return _PinnedChangeTimeStat(result, original_stat.st_ctime_ns)
        return result

    monkeypatch.setattr("lib.artifacts.artifact_manifest.os.fstat", pinned_fstat)
    reader = ProjectArtifactManifestAdapter(project, clock_ns=clock_ns)
    before = reader.get_entry(key)
    assert before is not None
    rewritten_basis = ArtifactBasis.build("test/script", kind_version=1, inputs={"revision": "in-place"})
    raw = manifest_path.read_bytes()
    rewritten = raw.replace(before.basis_digest.encode(), rewritten_basis.digest.encode())
    assert len(rewritten) == len(raw)

    with manifest_path.open("r+b") as handle:
        handle.write(rewritten)
    os.utime(manifest_path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))

    after = reader.get_entry(key)
    assert after is not None
    assert after.basis_digest == (rewritten_basis.digest if sees_rewrite else before.basis_digest)


def test_bind_manifest_read_cache_isolates_dual_data_roots_and_cold_vs_warm_scopes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit ManifestReadCache bindings isolate warm parses across data roots and cold scopes."""

    root_a = tmp_path / "root-a"
    root_b = tmp_path / "root-b"
    root_a.mkdir()
    root_b.mkdir()
    project_a, _ = _registered_script_project(root_a, "demo")
    project_b, _ = _registered_script_project(root_b, "demo")
    key = ArtifactKey.episode_script(1)
    cache_a = ManifestReadCache()
    cache_b = ManifestReadCache()
    parses = count_manifest_parses(monkeypatch)

    with bind_manifest_read_cache(cache_a):
        assert ProjectArtifactManifestAdapter(project_a).get_entry(key) is not None
        assert ProjectArtifactManifestAdapter(project_a).get_entry(key) is not None
        assert parses["parses"] == 1

        with bind_manifest_read_cache(cache_b):
            assert ProjectArtifactManifestAdapter(project_a).get_entry(key) is not None
            assert ProjectArtifactManifestAdapter(project_b).get_entry(key) is not None
            assert ProjectArtifactManifestAdapter(project_b).get_entry(key) is not None
            assert parses["parses"] == 3

        assert ProjectArtifactManifestAdapter(project_a).get_entry(key) is not None
        assert parses["parses"] == 3

        cache_a.clear()
        assert ProjectArtifactManifestAdapter(project_a).get_entry(key) is not None
        assert parses["parses"] == 4


def test_project_adapter_replace_failure_preserves_manifest_and_cleans_temp_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    scripts = project / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "episode_1.json").write_text("{}", encoding="utf-8")
    (scripts / "episode_2.json").write_text("{}", encoding="utf-8")
    basis = ArtifactBasis.build("test/script", kind_version=1, inputs={"script_plan": "source"})
    manifest = ArtifactManifest(ProjectArtifactManifestAdapter(project))
    first_key = ArtifactKey.episode_script(1)
    second_key = ArtifactKey.episode_script(2)
    assert manifest.register(first_key, artifact_path="scripts/episode_1.json", basis=basis)
    manifest_path = project / MANIFEST_FILENAME
    original_bytes = manifest_path.read_bytes()
    original_replace = os.replace

    def fail_replace(
        source: str | bytes | Path,
        destination: str | bytes | Path,
        *,
        src_dir_fd: int | None = None,
        dst_dir_fd: int | None = None,
    ) -> None:
        is_anchored_manifest = (
            os.fsdecode(destination) == MANIFEST_FILENAME and src_dir_fd is not None and dst_dir_fd == src_dir_fd
        )
        if is_anchored_manifest or Path(os.fsdecode(destination)) == manifest_path:
            raise OSError("injected replace failure")
        if src_dir_fd is None and dst_dir_fd is None:
            original_replace(source, destination)
        else:
            original_replace(source, destination, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    monkeypatch.setattr("lib.artifacts.artifact_manifest.os.replace", fail_replace)

    with pytest.raises(ArtifactManifestError, match="replace artifact manifest"):
        manifest.register(second_key, artifact_path="scripts/episode_2.json", basis=basis)

    assert manifest_path.read_bytes() == original_bytes
    assert list(project.glob(f"{MANIFEST_FILENAME}.*.tmp")) == []
    assert (
        manifest.compare(first_key, artifact_path="scripts/episode_1.json", basis=basis).status
        is ArtifactStatus.CURRENT
    )
    assert (
        manifest.compare(second_key, artifact_path="scripts/episode_2.json", basis=basis).status
        is ArtifactStatus.MISSING
    )


@pytest.mark.parametrize("force_python_link_fallback", [False, True])
def test_project_adapter_blocks_escape_and_symlink_artifact_paths(
    tmp_path: Path,
    force_python_link_fallback: bool,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text('{"secret":true}', encoding="utf-8")
    (project / "linked-file.json").symlink_to(outside)
    (project / "linked-dir").symlink_to(tmp_path, target_is_directory=True)
    manifest = ArtifactManifest(
        ProjectArtifactManifestAdapter(project, nofollow_supported=not force_python_link_fallback)
    )
    key = ArtifactKey.episode_script(1)
    basis = ArtifactBasis.build("test/script", kind_version=1, inputs={"script_plan": "source"})

    traversal = manifest.compare(key, artifact_path="../outside.json", basis=basis)
    absolute = manifest.compare(key, artifact_path=str(outside), basis=basis)
    file_link = manifest.compare(key, artifact_path="linked-file.json", basis=basis)
    parent_link = manifest.compare(key, artifact_path="linked-dir/outside.json", basis=basis)

    assert traversal.status is ArtifactStatus.BLOCKED
    assert absolute.status is ArtifactStatus.BLOCKED
    assert file_link.status is ArtifactStatus.BLOCKED
    assert parent_link.status is ArtifactStatus.BLOCKED
    assert traversal.blocker is not None
    assert traversal.blocker.code == "artifact_path_invalid"
    assert absolute.blocker is not None
    assert absolute.blocker.code == "artifact_path_invalid"
    assert file_link.blocker is not None
    assert file_link.blocker.code == "artifact_symlink"
    assert parent_link.blocker is not None
    assert parent_link.blocker.code == "artifact_symlink"
    with pytest.raises(ArtifactRegistrationError):
        manifest.register(key, artifact_path="linked-file.json", basis=basis)
    assert outside.read_text(encoding="utf-8") == '{"secret":true}'


@pytest.mark.parametrize("inspection_path", ["posix", "portable"])
def test_project_adapter_rejects_in_place_write_during_content_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    inspection_path: str,
) -> None:
    if inspection_path == "posix" and os.name != "posix":
        pytest.skip("descriptor traversal is the POSIX artifact inspection path")
    project = tmp_path / "project"
    project.mkdir()
    artifact = project / "episode.json"
    artifact.write_bytes(b"formal-provider-input")
    original_identity = (artifact.stat().st_dev, artifact.stat().st_ino)
    adapter = ProjectArtifactManifestAdapter(project)
    original_read = os.read
    mutated = False

    def mutate_after_first_read(fd: int, length: int) -> bytes:
        nonlocal mutated
        chunk = original_read(fd, length)
        if chunk and not mutated:
            with artifact.open("ab") as handle:
                handle.write(b"-concurrent-update")
            mutated = True
        return chunk

    monkeypatch.setattr("lib.artifacts.artifact_manifest.os.read", mutate_after_first_read)

    if inspection_path == "posix":
        observation = adapter._inspect_artifact_posix("episode.json", include_content_digest=True)
    else:
        observation = adapter._inspect_artifact_portable("episode.json", include_content_digest=True)

    assert mutated
    assert (artifact.stat().st_dev, artifact.stat().st_ino) == original_identity
    assert not observation.present
    assert observation.blocker is not None
    assert observation.blocker.code == "artifact_unreadable"


@pytest.mark.parametrize("runtime_path", [MANIFEST_FILENAME, LOCK_FILENAME])
@pytest.mark.parametrize("force_python_link_fallback", [False, True])
def test_project_adapter_refuses_runtime_file_symlinks(
    tmp_path: Path,
    runtime_path: str,
    force_python_link_fallback: bool,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    artifact = project / "episode.json"
    artifact.write_text("{}", encoding="utf-8")
    outside = tmp_path / "outside.json"
    outside.write_text("do not touch", encoding="utf-8")
    (project / runtime_path).symlink_to(outside)
    manifest = ArtifactManifest(
        ProjectArtifactManifestAdapter(project, nofollow_supported=not force_python_link_fallback)
    )
    key = ArtifactKey.episode_script(1)
    basis = ArtifactBasis.build("test/script", kind_version=1, inputs={"script_plan": "source"})

    comparison = manifest.compare(key, artifact_path="episode.json", basis=basis)

    assert comparison.status is ArtifactStatus.BLOCKED
    assert comparison.blocker is not None
    assert comparison.blocker.code == "manifest_unreadable"
    with pytest.raises(ArtifactManifestError):
        manifest.register(key, artifact_path="episode.json", basis=basis)
    assert outside.read_text(encoding="utf-8") == "do not touch"


def _assert_manifest_blocked(tmp_path: Path, malformed: bytes) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "episode.json").write_text("{}", encoding="utf-8")
    manifest_path = project / MANIFEST_FILENAME
    manifest_path.write_bytes(malformed)
    manifest = ArtifactManifest(ProjectArtifactManifestAdapter(project))
    key = ArtifactKey.episode_script(1)
    basis = ArtifactBasis.build("test/script", kind_version=1, inputs={"script_plan": "source"})

    comparison = manifest.compare(key, artifact_path="episode.json", basis=basis)

    assert comparison.status is ArtifactStatus.BLOCKED
    assert comparison.blocker is not None
    assert comparison.blocker.code == "manifest_unreadable"
    with pytest.raises(ArtifactManifestError):
        manifest.register(key, artifact_path="episode.json", basis=basis)
    assert manifest_path.read_bytes() == malformed


@pytest.mark.parametrize("schema_version", [999, True, 1.0])
def test_project_adapter_reports_invalid_manifest_schema_version_as_blocked_without_reset(
    tmp_path: Path,
    schema_version: object,
) -> None:
    malformed = json.dumps(
        {"entries": {}, "hash_algorithm": HASH_ALGORITHM, "schema_version": schema_version},
        separators=(",", ":"),
    ).encode()
    _assert_manifest_blocked(tmp_path, malformed)


@pytest.mark.parametrize("duplicate_location", ["top-level", "entry"])
def test_project_adapter_reports_duplicate_manifest_fields_as_blocked_without_reset(
    tmp_path: Path,
    duplicate_location: str,
) -> None:
    key = ArtifactKey.episode_script(1)
    basis = ArtifactBasis.build("test/script", kind_version=1, inputs={"script_plan": "source"})
    encoded_key = key.encode()
    entry = json.dumps(
        {"artifact_path": "episode.json", "basis_digest": basis.digest},
        separators=(",", ":"),
    )
    if duplicate_location == "top-level":
        malformed_text = (
            f'{{"entries":{{}},"hash_algorithm":"{HASH_ALGORITHM}","schema_version":999,"schema_version":1}}'
        )
    else:
        malformed_text = (
            f'{{"entries":{{"{encoded_key}":{entry},"{encoded_key}":{entry}}},'
            f'"hash_algorithm":"{HASH_ALGORITHM}","schema_version":1}}'
        )
    _assert_manifest_blocked(tmp_path, malformed_text.encode("utf-8"))


def test_project_adapter_hashes_content_through_a_binary_descriptor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Content digests must come from the raw bytes: a CRLF / 0x1A payload hashes like ``sha256`` of the file.

    Platforms whose C runtime defaults descriptors to text mode translate line endings and stop at
    ``0x1A`` unless the open request carries ``O_BINARY``; the portable content path and the manifest
    read path must both request it whenever the platform defines the flag, and the digest must equal
    the byte-for-byte hash either way.
    """
    project = tmp_path / "project"
    project.mkdir()
    payload = b'{"a":1}\r\n\x1a{"trailing":2}\r\n'
    (project / "episode.json").write_bytes(payload)
    fake_binary_flag = 0x8000
    monkeypatch.setattr(os, "O_BINARY", fake_binary_flag, raising=False)
    original_open = os.open
    open_flags: dict[str, list[int]] = {"episode.json": [], MANIFEST_FILENAME: []}

    def record_open(path: str | bytes | Path, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        name = os.path.basename(os.fsdecode(path))
        if name in open_flags:
            open_flags[name].append(flags)
        return original_open(path, flags & ~fake_binary_flag, mode, dir_fd=dir_fd)

    monkeypatch.setattr("lib.artifacts.artifact_manifest.os.open", record_open)
    adapter = ProjectArtifactManifestAdapter(project, nofollow_supported=False)

    snapshot = adapter.inspect_artifact_content("episode.json")

    assert snapshot.present
    assert snapshot.content_digest == hashlib.sha256(payload).hexdigest()

    manifest = ArtifactManifest(adapter)
    key = ArtifactKey.episode_script(1)
    basis = ArtifactBasis.build("test/script", kind_version=1, inputs={"script_plan": "source"})
    manifest.register(key, artifact_path="episode.json", basis=basis)
    assert manifest.compare(key, artifact_path="episode.json", basis=basis).status is ArtifactStatus.CURRENT

    for name, recorded in open_flags.items():
        assert recorded, name
        assert all(flags & fake_binary_flag for flags in recorded), (name, recorded)


@pytest.mark.invariant
@pytest.mark.skipif(os.name != "posix", reason="batch_inspect caches POSIX dir_fd handles")
def test_batch_inspect_matches_direct_inspect_across_artifact_states() -> None:
    import tempfile

    from hypothesis import given
    from hypothesis import strategies as st

    state = st.sampled_from(("present", "missing_file", "missing_dir", "symlink_file", "symlink_dir"))

    @given(states=st.tuples(state, state, state))
    def _check(states: tuple[str, str, str]) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            project = root / "project"
            outside = root / "outside"
            project.mkdir()
            outside.mkdir()
            outside_file = outside / "leak.txt"
            outside_file.write_text("outside", encoding="utf-8")

            paths: list[str] = []
            for idx, state in enumerate(states):
                bucket = f"bucket_{idx}"
                rel = f"{bucket}/nested/item.bin"
                paths.append(rel)
                if state == "present":
                    target = project / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(b"ok")
                elif state == "missing_file":
                    (project / bucket / "nested").mkdir(parents=True, exist_ok=True)
                elif state == "missing_dir":
                    pass
                elif state == "symlink_file":
                    target = project / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.symlink_to(outside_file)
                elif state == "symlink_dir":
                    (project / bucket).symlink_to(outside, target_is_directory=True)

            adapter = ProjectArtifactManifestAdapter(project)
            direct = [adapter.inspect_artifact(path) for path in paths]
            with adapter.batch_inspect():
                batched_first = [adapter.inspect_artifact(path) for path in paths]
                batched_second = [adapter.inspect_artifact(path) for path in paths]

            def _signature(obs: list) -> list[tuple[str, bool, str | None]]:
                return [(item.artifact_path, item.present, item.blocker.code if item.blocker else None) for item in obs]

            assert _signature(batched_first) == _signature(direct)
            assert _signature(batched_second) == _signature(direct)

    _check()


def _observation_fields(obs: Any) -> dict[str, Any]:
    file_stat = obs.file_stat
    stat_fields = (
        None
        if file_stat is None
        else (
            file_stat.st_dev,
            file_stat.st_ino,
            file_stat.st_mode,
            file_stat.st_size,
            file_stat.st_mtime_ns,
            file_stat.st_ctime_ns,
            file_stat.st_uid,
            file_stat.st_gid,
        )
    )
    return {
        "artifact_path": obs.artifact_path,
        "present": obs.present,
        "content_digest": obs.content_digest,
        "content_bytes": obs.content_bytes,
        "blocker_code": obs.blocker.code if obs.blocker is not None else None,
        "blocker_path": obs.blocker.path if obs.blocker is not None else None,
        "file_stat": stat_fields,
    }


def _open_fd_count() -> int:
    fd_dir = "/proc/self/fd" if os.path.isdir("/proc/self/fd") else "/dev/fd"
    return len(os.listdir(fd_dir))


@pytest.mark.invariant
@pytest.mark.skipif(os.name != "posix", reason="POSIX scandir batch inspection fast path")
def test_batch_inspect_field_for_field_parity_across_all_artifact_edge_cases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    project.mkdir()
    outside.mkdir()
    outside_file = outside / "secret.bin"
    outside_file.write_bytes(b"outside-secret")

    # Normal regular file, 0-byte regular file, root-level file, missing file in existing dir, missing parent dir
    (project / "normal").mkdir()
    (project / "normal" / "regular.png").write_bytes(b"\x89PNG\r\n\x1a\ncontent")
    (project / "normal" / "empty.png").write_bytes(b"")
    (project / "root_item.png").write_bytes(b"root-bytes")

    # Symlinked file & symlinked parent directory
    (project / "links").mkdir()
    (project / "links" / "file_link.png").symlink_to(outside_file)
    (project / "linked_parent").symlink_to(outside, target_is_directory=True)

    # Directory at file path & FIFO special file
    (project / "special" / "dir_at_path.png").mkdir(parents=True)
    fifo_path = project / "special" / "fifo_at_path.png"
    os.mkfifo(fifo_path)

    # Permission edge cases: chmod 000, chmod 044 (owner lacks read bit), 0-byte chmod 000
    perms_dir = project / "perms"
    perms_dir.mkdir()
    chmod_000 = perms_dir / "unreadable_000.png"
    chmod_044 = perms_dir / "owner_no_read_044.png"
    chmod_empty_000 = perms_dir / "unreadable_empty_000.png"
    chmod_000.write_bytes(b"cannot-read")
    chmod_044.write_bytes(b"owner-cannot-read")
    chmod_empty_000.write_bytes(b"")

    paths = [
        "normal/regular.png",
        "normal/empty.png",
        "normal/missing.png",
        "missing_dir/nested/item.png",
        "root_item.png",
        "links/file_link.png",
        "linked_parent/secret.bin",
        "special/dir_at_path.png",
        "special/fifo_at_path.png",
        "perms/unreadable_000.png",
        "perms/owner_no_read_044.png",
        "perms/unreadable_empty_000.png",
    ]
    fast_path_only = [
        "normal/regular.png",
        "normal/empty.png",
        "normal/missing.png",
        "missing_dir/nested/item.png",
        "root_item.png",
    ]

    chmod_000.chmod(0o000)
    chmod_044.chmod(0o044)
    chmod_empty_000.chmod(0o000)
    try:
        adapter = ProjectArtifactManifestAdapter(project)
        direct = {path: adapter.inspect_artifact(path) for path in paths}

        with adapter.batch_inspect():
            batched_first = {path: adapter.inspect_artifact(path) for path in paths}
            batched_second = {path: adapter.inspect_artifact(path) for path in paths}
            # Content digest inspection inside batch_inspect still hashes via openat
            content_obs = adapter.inspect_artifact_content("normal/regular.png")

        for path in paths:
            assert _observation_fields(batched_first[path]) == _observation_fields(direct[path]), path
            assert _observation_fields(batched_second[path]) == _observation_fields(direct[path]), path

        # Verify specific blocker codes for security edge cases
        assert batched_first["links/file_link.png"].blocker is not None
        assert batched_first["links/file_link.png"].blocker.code == "artifact_symlink"
        assert batched_first["linked_parent/secret.bin"].blocker is not None
        assert batched_first["linked_parent/secret.bin"].blocker.code == "artifact_symlink"
        assert batched_first["special/dir_at_path.png"].blocker is not None
        assert batched_first["special/dir_at_path.png"].blocker.code == "artifact_not_regular_file"
        assert batched_first["special/fifo_at_path.png"].blocker is not None
        assert batched_first["special/fifo_at_path.png"].blocker.code == "artifact_not_regular_file"
        if hasattr(os, "geteuid") and os.geteuid() != 0:
            for unreadable_path in (
                "perms/unreadable_000.png",
                "perms/owner_no_read_044.png",
                "perms/unreadable_empty_000.png",
            ):
                assert batched_first[unreadable_path].present is False
                assert batched_first[unreadable_path].blocker is not None
                assert batched_first[unreadable_path].blocker.code == "artifact_unreadable"

        # Content digest inspection is unaffected by the presence-only scandir fast path
        assert content_obs.present is True
        assert content_obs.content_digest == hashlib.sha256(b"\x89PNG\r\n\x1a\ncontent").hexdigest()

        # Verify presence-only batch inspection performs zero per-file open/read syscalls on fast-path files
        if hasattr(os, "geteuid") and os.geteuid() != 0:
            orig_open = os.open
            orig_read = os.read
            file_opens: list[str] = []
            reads = 0

            def spy_open(path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
                if not (flags & getattr(os, "O_DIRECTORY", 0)):
                    file_opens.append(os.fsdecode(path))
                return orig_open(path, flags, mode, dir_fd=dir_fd)

            def spy_read(fd: int, length: int) -> bytes:
                nonlocal reads
                reads += 1
                return orig_read(fd, length)

            monkeypatch.setattr("lib.artifacts.manifest_storage.os.open", spy_open)
            monkeypatch.setattr("lib.artifacts.manifest_storage.os.read", spy_read)
            with adapter.batch_inspect():
                for path in fast_path_only:
                    assert _observation_fields(adapter.inspect_artifact(path)) == _observation_fields(direct[path])
            assert file_opens == []
            assert reads == 0
    finally:
        for path in (chmod_000, chmod_044, chmod_empty_000):
            if path.exists():
                path.chmod(0o600)


@pytest.mark.skipif(os.name != "posix", reason="POSIX scandir batch inspection fallback invariants")
def test_batch_inspect_scandir_fallback_invariants(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import stat as stat_mod

    import lib.artifacts.manifest_storage as storage_mod

    project = tmp_path / "project"
    (project / "characters").mkdir(parents=True)
    sample = project / "characters" / "Alice.png"
    sample.write_bytes(b"alice-image")
    adapter = ProjectArtifactManifestAdapter(project)

    # 1. Unit checks for _posix_stat_proven_readable across owner/group/other/root boundaries
    class _FakeStat:
        def __init__(self, mode: int, uid: int, gid: int) -> None:
            self.st_mode = stat_mod.S_IFREG | mode
            self.st_uid = uid
            self.st_gid = gid

    check_readable = storage_mod._posix_stat_proven_readable
    assert check_readable(_FakeStat(0o777, 1000, 100), 0, frozenset({0})) is False  # type: ignore[arg-type]
    assert check_readable(_FakeStat(0o777, 1000, 100), None, frozenset({100})) is False  # type: ignore[arg-type]
    assert check_readable(_FakeStat(0o044, 1000, 100), 1000, frozenset({100})) is False  # type: ignore[arg-type]
    assert check_readable(_FakeStat(0o400, 1000, 100), 1000, frozenset({100})) is True  # type: ignore[arg-type]
    assert check_readable(_FakeStat(0o004, 2000, 100), 1000, frozenset({100})) is False  # type: ignore[arg-type]
    assert check_readable(_FakeStat(0o040, 2000, 100), 1000, frozenset({100})) is True  # type: ignore[arg-type]
    assert check_readable(_FakeStat(0o004, 2000, 200), 1000, frozenset({100})) is True  # type: ignore[arg-type]
    assert check_readable(_FakeStat(0o000, 2000, 200), 1000, frozenset({100})) is False  # type: ignore[arg-type]
    assert check_readable(_FakeStat(0o040, 2000, 100), 1000, lambda: None) is False  # type: ignore[arg-type]

    direct_exact = adapter.inspect_artifact("characters/Alice.png")
    direct_alias = adapter.inspect_artifact("characters/alice.png")

    # 2. Case-alias fallback matches OS kernel semantics on both case-insensitive (macOS) and case-sensitive (Linux)
    with adapter.batch_inspect():
        assert _observation_fields(adapter.inspect_artifact("characters/Alice.png")) == _observation_fields(
            direct_exact
        )
        assert _observation_fields(adapter.inspect_artifact("characters/alice.png")) == _observation_fields(
            direct_alias
        )

    # 3. Root user (euid == 0) disables scandir fast path and falls back to direct openat
    scandir_calls = 0
    orig_scandir = os.scandir

    def counting_scandir(path: Any = ".") -> Any:
        nonlocal scandir_calls
        scandir_calls += 1
        return orig_scandir(path)

    with monkeypatch.context() as mp:
        mp.setattr(storage_mod.os, "geteuid", lambda: 0)
        mp.setattr(storage_mod.os, "scandir", counting_scandir)
        with adapter.batch_inspect():
            obs = adapter.inspect_artifact("characters/Alice.png")
        assert _observation_fields(obs) == _observation_fields(direct_exact)
        assert scandir_calls == 0

    # 4. os.scandir raising OSError falls back cleanly without leaking fds
    def failing_scandir(path: Any = ".") -> Any:
        raise OSError("injected scandir failure")

    before_fds = _open_fd_count()
    with monkeypatch.context() as mp:
        mp.setattr(storage_mod.os, "scandir", failing_scandir)
        with adapter.batch_inspect():
            obs = adapter.inspect_artifact("characters/Alice.png")
        assert _observation_fields(obs) == _observation_fields(direct_exact)
    assert _open_fd_count() == before_fds

    # 5. Unsupported os.scandir(fd) falls back cleanly to direct openat
    with monkeypatch.context() as mp:
        mp.setattr(storage_mod, "_SCANDIR_SUPPORTS_FD", False)
        with adapter.batch_inspect():
            obs = adapter.inspect_artifact("characters/Alice.png")
        assert _observation_fields(obs) == _observation_fields(direct_exact)


@pytest.mark.skipif(os.name != "posix", reason="POSIX scandir batch inspection concurrency and write boundary")
def test_batch_inspect_concurrent_deletion_replacement_and_write_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    (project / "shots").mkdir(parents=True)
    outside.mkdir()
    outside_file = outside / "escape.png"
    outside_file.write_bytes(b"outside")

    shot = project / "shots" / "E1S01.png"
    shot.write_bytes(b"v1")
    adapter = ProjectArtifactManifestAdapter(project)

    # 1. File replacement, symlink swap, and deletion across consecutive batch_inspect sessions
    with adapter.batch_inspect():
        obs_v1 = adapter.inspect_artifact("shots/E1S01.png")
    assert obs_v1.present
    assert obs_v1.file_stat is not None

    staged = project / "shots" / "E1S01.tmp"
    staged.write_bytes(b"v2-longer-payload")
    staged.replace(shot)
    with adapter.batch_inspect():
        obs_v2 = adapter.inspect_artifact("shots/E1S01.png")
    assert obs_v2.present
    assert obs_v2.file_stat is not None
    assert obs_v2.file_stat.st_size == len(b"v2-longer-payload")

    shot.unlink()
    shot.symlink_to(outside_file)
    with adapter.batch_inspect():
        obs_symlink = adapter.inspect_artifact("shots/E1S01.png")
    assert not obs_symlink.present
    assert obs_symlink.blocker is not None
    assert obs_symlink.blocker.code == "artifact_symlink"

    shot.unlink()
    with adapter.batch_inspect():
        obs_deleted = adapter.inspect_artifact("shots/E1S01.png")
    assert not obs_deleted.present
    assert obs_deleted.blocker is None

    # 2. Local file deleted inside an enclosing batch_inspect before replace_entries_atomically acquires lock
    shot.write_bytes(b"present-before-lock")
    key = ArtifactKey.episode_storyboard(1, "E1S01")
    entry = ArtifactManifestEntry(
        artifact_path="shots/E1S01.png",
        basis_digest=ArtifactBasis.build("shot", kind_version=1, inputs={"v": 1}).digest,
    )
    orig_locked = adapter._locked

    def delete_shot_before_lock() -> Any:
        shot.unlink(missing_ok=True)
        return orig_locked()

    monkeypatch.setattr(adapter, "_locked", delete_shot_before_lock)
    with adapter.batch_inspect():
        assert adapter.inspect_artifact("shots/E1S01.png").present is True
        with pytest.raises(ArtifactRegistrationError, match="artifact is not present"):
            adapter.replace_entries_atomically({key: entry})
        # Enclosing batch snapshot was invalidated by the write boundary too
        assert adapter.inspect_artifact("shots/E1S01.png").present is False

    # 3. Concurrent file creation/deletion/replacement while another thread runs batch_inspect
    concurrent_dir = project / "concurrent"
    concurrent_dir.mkdir()
    names = [f"item_{i}.bin" for i in range(24)]
    for name in names:
        (concurrent_dir / name).write_bytes(b"init")

    stop = False

    def mutator() -> None:
        idx = 0
        while not stop:
            target = concurrent_dir / names[idx % len(names)]
            tmp = concurrent_dir / f".tmp_{idx % 4}"
            try:
                if idx % 3 == 0:
                    target.unlink(missing_ok=True)
                else:
                    tmp.write_bytes(f"rev-{idx}".encode())
                    tmp.replace(target)
            except OSError:
                pass
            idx += 1

    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(mutator)
        try:
            for _ in range(15):
                reader = ProjectArtifactManifestAdapter(project)
                with reader.batch_inspect():
                    for name in names:
                        obs = reader.inspect_artifact(f"concurrent/{name}")
                        assert obs.artifact_path == f"concurrent/{name}"
                        assert isinstance(obs.present, bool)
        finally:
            stop = True
            fut.result(timeout=10)


@pytest.mark.skipif(os.name != "posix", reason="POSIX file descriptor leak verification")
def test_batch_inspect_leaks_zero_file_descriptors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lib.artifacts.manifest_storage as storage_mod

    project = tmp_path / "project"
    for folder in ("a", "b/nested", "c/deep/leaf"):
        target = project / folder
        target.mkdir(parents=True)
        for i in range(5):
            (target / f"file_{i}.bin").write_bytes(b"data")

    adapter = ProjectArtifactManifestAdapter(project)
    paths = [
        "a/file_0.bin",
        "b/nested/file_1.bin",
        "c/deep/leaf/file_2.bin",
        "c/deep/leaf/missing.bin",
        "nonexistent/file.bin",
    ]

    # Warm up once to avoid one-time lazy imports/locks affecting fd counts
    with adapter.batch_inspect():
        for path in paths:
            adapter.inspect_artifact(path)

    baseline_fds = _open_fd_count()

    # 1. Normal completion
    with adapter.batch_inspect():
        for path in paths:
            adapter.inspect_artifact(path)
    assert _open_fd_count() == baseline_fds

    # 2. Exception raised inside batch_inspect context
    def _inspect_then_raise() -> None:
        with adapter.batch_inspect():
            adapter.inspect_artifact("a/file_0.bin")
            adapter.inspect_artifact("c/deep/leaf/file_2.bin")
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        _inspect_then_raise()
    assert _open_fd_count() == baseline_fds

    # 3. os.scandir raises OSError (must not leak fds)
    with monkeypatch.context() as mp:
        mp.setattr(storage_mod.os, "scandir", lambda _fd: (_ for _ in ()).throw(OSError("scandir fail")))
        with adapter.batch_inspect():
            for path in paths:
                adapter.inspect_artifact(path)
    assert _open_fd_count() == baseline_fds

    # 4. Mid-iteration OSError inside scandir iterator (must close iterator & dup'd fd)
    orig_scandir = os.scandir

    class _ExplodingIterator:
        def __init__(self, real: Any) -> None:
            self._real = real

        def __enter__(self) -> _ExplodingIterator:
            self._real.__enter__()
            return self

        def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            self._real.__exit__(exc_type, exc, tb)

        def __iter__(self) -> _ExplodingIterator:
            return self

        def __next__(self) -> Any:
            raise OSError("mid-scan error")

    with monkeypatch.context() as mp:
        mp.setattr(storage_mod.os, "scandir", lambda fd: _ExplodingIterator(orig_scandir(fd)))
        with adapter.batch_inspect():
            for path in paths:
                adapter.inspect_artifact(path)
    assert _open_fd_count() == baseline_fds

    # 5. Root identity check failure on batch_inspect entry (must close root_fd)
    with monkeypatch.context() as mp:
        mp.setattr(
            adapter,
            "_assert_open_project_root_identity",
            lambda _fd: (_ for _ in ()).throw(ArtifactManifestError("root replaced")),
        )
        with adapter.batch_inspect():
            pass
    assert _open_fd_count() == baseline_fds
