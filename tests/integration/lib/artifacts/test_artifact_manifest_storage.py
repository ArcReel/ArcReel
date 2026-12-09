import base64
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from lib.artifacts.artifact_manifest import (
    HASH_ALGORITHM,
    LOCK_FILENAME,
    MANIFEST_FILENAME,
    MANIFEST_READ_CACHE_PROJECT_LIMIT,
    MANIFEST_REPLACE_RETRY_DELAYS_SECONDS,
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
    get_manifest_read_cache,
)
from lib.artifacts.visual_artifact_provenance import visual_file_digest
from tests.integration.lib.manifest_parse_support import count_manifest_parses

_RUNTIME_FIFO_COMPARISON = """
import json
import sys
from pathlib import Path

from lib.artifacts.artifact_manifest import ArtifactBasis, ArtifactKey, ArtifactManifest, ProjectArtifactManifestAdapter

project = Path(sys.argv[1])
comparison = ArtifactManifest(ProjectArtifactManifestAdapter(project)).compare(
    ArtifactKey.episode_script(1),
    artifact_path="episode.json",
    basis=ArtifactBasis.build("test/script", kind_version=1, inputs={"script_plan": "source"}),
)
print(json.dumps({
    "status": comparison.status.value,
    "blocker": comparison.blocker.code if comparison.blocker is not None else None,
}))
"""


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


def test_project_adapter_rejects_a_second_key_claiming_an_existing_formal_path(tmp_path: Path) -> None:
    project = tmp_path / "project"
    artifact = project / "videos" / "scene_E1S01.mp4"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"episode-one")
    adapter = ProjectArtifactManifestAdapter(project)
    first_key = ArtifactKey.episode_video(1, "E1S01")
    second_key = ArtifactKey.episode_video(2, "E1S01")
    first_entry = ArtifactManifestEntry(
        artifact_path="videos/scene_E1S01.mp4",
        basis_digest=ArtifactBasis.build("video", kind_version=1, inputs={"episode": 1}).digest,
    )
    second_entry = ArtifactManifestEntry(
        artifact_path="videos/scene_E1S01.mp4",
        basis_digest=ArtifactBasis.build("video", kind_version=1, inputs={"episode": 2}).digest,
    )
    assert adapter.put_entry(first_key, first_entry)
    manifest_before = (project / MANIFEST_FILENAME).read_bytes()

    with pytest.raises(ArtifactManifestError, match=r"formal artifact path.*multiple keys"):
        adapter.put_entry(second_key, second_entry)

    assert (project / MANIFEST_FILENAME).read_bytes() == manifest_before
    assert adapter.snapshot_entries() == {first_key: first_entry}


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


def test_stale_comparison_preserves_paid_artifact_and_manifest(tmp_path: Path) -> None:
    project = tmp_path / "project"
    artifact = project / "videos" / "E1S01.mp4"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"paid-video-bytes")
    key = ArtifactKey.episode_video(1, "E1S01")
    recorded_basis = ArtifactBasis.build("test/video", kind_version=1, inputs={"prompt": "first"})
    current_basis = ArtifactBasis.build("test/video", kind_version=1, inputs={"prompt": "changed"})
    manifest = ArtifactManifest(ProjectArtifactManifestAdapter(project))
    assert manifest.register(key, artifact_path="videos/E1S01.mp4", basis=recorded_basis)
    manifest_path = project / MANIFEST_FILENAME
    manifest_bytes = manifest_path.read_bytes()

    comparison = manifest.compare(key, artifact_path="videos/E1S01.mp4", basis=current_basis)

    assert comparison.status is ArtifactStatus.STALE
    assert comparison.usable
    assert artifact.read_bytes() == b"paid-video-bytes"
    assert manifest_path.read_bytes() == manifest_bytes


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


def test_project_adapter_read_does_not_create_a_lock_file(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    adapter = ProjectArtifactManifestAdapter(project)

    assert adapter.get_entry(ArtifactKey.episode_script(1)) is None
    assert adapter.snapshot_entries() == {}
    assert not (project / LOCK_FILENAME).exists()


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
def test_project_adapter_reads_parse_each_manifest_version_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clock_ns: Any,
) -> None:
    """Readers share one parse per Manifest version and see a new version on the next read."""

    project, writer = _registered_script_project(tmp_path)
    first_key = ArtifactKey.episode_script(1)
    second_key = ArtifactKey.episode_script(2)
    get_manifest_read_cache().clear()
    parses = count_manifest_parses(monkeypatch)
    readers = [ProjectArtifactManifestAdapter(project, clock_ns=clock_ns) for _ in range(3)]

    for reader in readers:
        for _ in range(4):
            assert reader.get_entry(first_key) is not None
            assert set(reader.snapshot_entries()) == {first_key}
    assert parses["parses"] == 1

    second_basis = ArtifactBasis.build("test/script", kind_version=1, inputs={"revision": 2})
    assert writer.register(second_key, artifact_path="episode_2.json", basis=second_basis)
    parses_before_reads = parses["parses"]
    entry = readers[0].get_entry(second_key)

    assert entry is not None
    assert entry.basis_digest == second_basis.digest
    assert set(readers[1].snapshot_entries()) == {first_key, second_key}
    assert parses["parses"] == parses_before_reads + 1


def test_concurrent_readers_share_decoded_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project, _ = _registered_script_project(tmp_path)
    get_manifest_read_cache().clear()
    parses = count_manifest_parses(monkeypatch)
    ready = threading.Barrier(4)

    def read():
        adapter = ProjectArtifactManifestAdapter(project)
        ready.wait(timeout=5)
        return adapter.read_snapshot().entries

    with ThreadPoolExecutor(max_workers=4) as threads:
        futures = [threads.submit(read) for _ in range(4)]
        snapshots = [future.result() for future in futures]
    assert parses["parses"] == 1
    assert all(entries is snapshots[0] for entries in snapshots)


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


def test_project_adapter_snapshot_is_a_private_copy_for_the_caller(tmp_path: Path) -> None:
    project, _writer = _registered_script_project(tmp_path)
    adapter = ProjectArtifactManifestAdapter(project, clock_ns=_settled_clock_ns)
    key = ArtifactKey.episode_script(1)
    snapshot = adapter.snapshot_entries()
    assert isinstance(snapshot, dict)

    snapshot.clear()

    assert set(adapter.snapshot_entries()) == {key}
    assert set(ProjectArtifactManifestAdapter(project).snapshot_entries()) == {key}


def test_project_adapter_path_ownership_recovery_read_never_reaches_strict_readers(tmp_path: Path) -> None:
    """The relaxed recovery read is never reused by strict readers, even when recovery is abandoned."""

    project = tmp_path / "project"
    project.mkdir()
    first_key = ArtifactKey.episode_video(1, "E1S01")
    second_key = ArtifactKey.episode_video(2, "E1S01")
    first_entry = ArtifactManifestEntry(
        artifact_path="videos/scene_E1S01.mp4",
        basis_digest=ArtifactBasis.build("video", kind_version=1, inputs={"episode": 1}).digest,
    )
    conflicted = json.dumps(
        {
            "entries": {
                first_key.encode(): {
                    "artifact_path": first_entry.artifact_path,
                    "basis_digest": first_entry.basis_digest,
                },
                second_key.encode(): {
                    "artifact_path": first_entry.artifact_path,
                    "basis_digest": ArtifactBasis.build("video", kind_version=1, inputs={"episode": 2}).digest,
                },
            },
            "hash_algorithm": HASH_ALGORITHM,
            "schema_version": 1,
        }
    ).encode("utf-8")
    (project / MANIFEST_FILENAME).write_bytes(conflicted)
    adapter = ProjectArtifactManifestAdapter(project, clock_ns=_settled_clock_ns)

    def _abandon(entries: object) -> dict[ArtifactKey, ArtifactManifestEntry]:
        raise RuntimeError("recovery abandoned")

    with pytest.raises(RuntimeError, match="recovery abandoned"):
        adapter.repair_path_conflicted_entries_atomically(_abandon)
    with pytest.raises(ArtifactManifestError, match=r"formal artifact path.*multiple keys"):
        adapter.get_entry(first_key)

    assert adapter.repair_path_conflicted_entries_atomically(lambda entries: {first_key: entries[first_key]})
    assert adapter.snapshot_entries() == {first_key: first_entry}


def test_project_adapter_read_cache_survives_repeated_listing_of_many_projects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reading 64 projects in the same order twice parses each Manifest only once."""

    projects = [_registered_script_project(tmp_path, f"project-{index}")[0] for index in range(64)]
    key = ArtifactKey.episode_script(1)
    get_manifest_read_cache().clear()
    parses = count_manifest_parses(monkeypatch)

    for _ in range(2):
        for project in projects:
            assert ProjectArtifactManifestAdapter(project).get_entry(key) is not None
    assert parses["parses"] == len(projects)


def test_project_adapter_read_cache_is_bounded_across_projects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reading more projects than the cache holds evicts the least recently read one."""

    projects = [
        _registered_script_project(tmp_path, f"project-{index}")[0]
        for index in range(MANIFEST_READ_CACHE_PROJECT_LIMIT + 1)
    ]
    key = ArtifactKey.episode_script(1)
    get_manifest_read_cache().clear()
    parses = count_manifest_parses(monkeypatch)

    first = ProjectArtifactManifestAdapter(projects[0])
    assert first.get_entry(key) is not None
    assert first.get_entry(key) is not None
    assert parses["parses"] == 1
    for project in projects[1:]:
        assert ProjectArtifactManifestAdapter(project).get_entry(key) is not None
    assert parses["parses"] == len(projects)

    assert first.get_entry(key) is not None
    assert parses["parses"] == len(projects) + 1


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


@pytest.mark.skipif(os.name != "posix", reason="exclusive lock-file creation protects concurrent openat calls")
def test_project_adapter_creates_lock_file_exclusively(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = tmp_path / "project"
    project.mkdir()
    artifact = project / "episode.json"
    artifact.write_text("{}", encoding="utf-8")
    original_open = os.open
    lock_open_flags: list[int] = []

    def record_lock_open(
        path: str | bytes | Path,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        if dir_fd is not None and os.fsdecode(path) == LOCK_FILENAME:
            lock_open_flags.append(flags)
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr("lib.artifacts.artifact_manifest.os.open", record_lock_open)

    key = ArtifactKey.episode_script(1)
    adapter = ProjectArtifactManifestAdapter(project)
    assert ArtifactManifest(adapter).register(
        key,
        artifact_path="episode.json",
        basis=ArtifactBasis.build("test/script", kind_version=1, inputs={}),
    )
    assert lock_open_flags[0] & os.O_CREAT
    assert lock_open_flags[0] & os.O_EXCL

    lock_open_flags.clear()
    assert adapter.get_entry(key) is not None
    assert lock_open_flags == []
    assert adapter.delete_entry(key)
    assert len(lock_open_flags) == 2
    assert lock_open_flags[0] & os.O_EXCL
    assert not lock_open_flags[1] & os.O_CREAT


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


@pytest.mark.parametrize("refusals", [2, None], ids=("released", "held"))
def test_project_adapter_retries_a_replace_refused_while_a_reader_holds_the_manifest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    refusals: int | None,
) -> None:
    """Windows refuses replacing a file a lock-free reader holds open; the writer retries briefly.

    ``refusals=None`` keeps refusing: the writer gives up and the formal Manifest stays intact.
    """

    project, _writer = _registered_script_project(tmp_path)
    manifest = ArtifactManifest(ProjectArtifactManifestAdapter(project, sleep=lambda _seconds: None))
    manifest_path = project / MANIFEST_FILENAME
    original_bytes = manifest_path.read_bytes()
    original_replace = os.replace
    attempts: list[int] = []

    def refuse_replace(source: Any, destination: Any, **dir_fds: Any) -> None:
        if os.fsdecode(destination) in {MANIFEST_FILENAME, os.fsdecode(manifest_path)}:
            attempts.append(1)
            if refusals is None or len(attempts) <= refusals:
                raise PermissionError(13, "sharing violation", os.fsdecode(destination))
        original_replace(source, destination, **dir_fds)

    monkeypatch.setattr("lib.artifacts.artifact_manifest.os.replace", refuse_replace)
    key = ArtifactKey.episode_script(2)
    basis = ArtifactBasis.build("test/script", kind_version=1, inputs={"revision": 2})

    if refusals is None:
        with pytest.raises(ArtifactManifestError, match="replace artifact manifest"):
            manifest.register(key, artifact_path="episode_2.json", basis=basis)
        assert len(attempts) == len(MANIFEST_REPLACE_RETRY_DELAYS_SECONDS) + 1
        assert manifest_path.read_bytes() == original_bytes
        assert list(project.glob(f"{MANIFEST_FILENAME}.*.tmp")) == []
    else:
        assert manifest.register(key, artifact_path="episode_2.json", basis=basis)
        assert len(attempts) == refusals + 1
        assert manifest.compare(key, artifact_path="episode_2.json", basis=basis).status is ArtifactStatus.CURRENT


@pytest.mark.parametrize("refusals", [2, None], ids=("released", "held"))
def test_project_adapter_retries_removing_the_emptied_manifest_while_a_reader_holds_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    refusals: int | None,
) -> None:
    """Deleting the last entry removes the Manifest, which Windows refuses the same way as a replace."""

    project, _writer = _registered_script_project(tmp_path)
    adapter = ProjectArtifactManifestAdapter(project, sleep=lambda _seconds: None)
    manifest_path = project / MANIFEST_FILENAME
    original_unlink = os.unlink
    attempts: list[int] = []

    def refuse_unlink(path: Any, **dir_fd: Any) -> None:
        if os.fsdecode(path) in {MANIFEST_FILENAME, os.fsdecode(manifest_path)}:
            attempts.append(1)
            if refusals is None or len(attempts) <= refusals:
                raise PermissionError(13, "sharing violation", os.fsdecode(path))
        original_unlink(path, **dir_fd)

    monkeypatch.setattr("lib.artifacts.artifact_manifest.os.unlink", refuse_unlink)
    key = ArtifactKey.episode_script(1)

    if refusals is None:
        with pytest.raises(ArtifactManifestError, match="remove empty artifact manifest"):
            adapter.delete_entry(key)
        assert len(attempts) == len(MANIFEST_REPLACE_RETRY_DELAYS_SECONDS) + 1
        assert manifest_path.exists()
    else:
        assert adapter.delete_entry(key)
        assert len(attempts) == refusals + 1
        assert not manifest_path.exists()


def test_lock_free_read_retries_when_a_writer_replaces_the_manifest_mid_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without O_NOFOLLOW the open is bracketed by identity checks; a writer's replace in between is not a swap."""

    project, _writer = _registered_script_project(tmp_path)
    manifest_path = project / MANIFEST_FILENAME
    reader = ProjectArtifactManifestAdapter(project, nofollow_supported=False)
    get_manifest_read_cache().clear()
    original_open = os.open
    replaced = False

    def replace_then_open(path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        nonlocal replaced
        if not replaced and os.fsdecode(path) in {MANIFEST_FILENAME, os.fsdecode(manifest_path)}:
            replaced = True
            fresh = project / "fresh.tmp"
            fresh.write_bytes(manifest_path.read_bytes())
            os.replace(fresh, manifest_path)
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr("lib.artifacts.artifact_manifest.os.open", replace_then_open)

    entry = reader.get_entry(ArtifactKey.episode_script(1))

    assert replaced
    assert entry is not None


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


@pytest.mark.skipif(os.name != "posix", reason="dir_fd traversal is the POSIX symlink-race defense")
def test_project_adapter_blocks_parent_replaced_by_symlink_during_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    scripts = project / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "episode.json").write_text("inside", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "episode.json").write_text("outside", encoding="utf-8")
    manifest = ArtifactManifest(ProjectArtifactManifestAdapter(project))
    original_open = os.open
    swapped = False

    def swap_parent_then_open(
        path: str | bytes | Path,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal swapped
        path_text = os.fsdecode(path)
        opens_parent_by_fd = dir_fd is not None and path_text == "scripts"
        opens_final_by_path = Path(path_text) == scripts / "episode.json"
        if not swapped and (opens_parent_by_fd or opens_final_by_path):
            scripts.rename(project / "original-scripts")
            scripts.symlink_to(outside, target_is_directory=True)
            swapped = True
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr("lib.artifacts.artifact_manifest.os.open", swap_parent_then_open)

    comparison = manifest.compare(
        ArtifactKey.episode_script(1),
        artifact_path="scripts/episode.json",
        basis=ArtifactBasis.build("test/script", kind_version=1, inputs={"script_plan": "source"}),
    )

    assert swapped
    assert comparison.status is ArtifactStatus.BLOCKED
    assert comparison.blocker is not None
    assert comparison.blocker.code == "artifact_symlink"
    assert (outside / "episode.json").read_text(encoding="utf-8") == "outside"


@pytest.mark.skipif(os.name != "posix", reason="Python identity checks backstop platforms without O_NOFOLLOW")
def test_project_adapter_blocks_file_symlink_swap_without_no_follow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    artifact = project / "episode.json"
    artifact.write_text("inside", encoding="utf-8")
    outside = tmp_path / "outside.json"
    outside.write_text("outside", encoding="utf-8")
    adapter = ProjectArtifactManifestAdapter(project, nofollow_supported=False)
    original_open = os.open
    swapped = False

    def swap_file_then_open(
        path: str | bytes | Path,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal swapped
        if not swapped and dir_fd is not None and os.fsdecode(path) == "episode.json":
            artifact.rename(project / "original-episode.json")
            artifact.symlink_to(outside)
            swapped = True
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr("lib.artifacts.artifact_manifest.os.open", swap_file_then_open)

    observation = adapter.inspect_artifact("episode.json")

    assert swapped
    assert not observation.present
    assert observation.blocker is not None
    assert observation.blocker.code == "artifact_symlink"


@pytest.mark.skipif(os.name != "posix", reason="Python identity checks backstop platforms without O_NOFOLLOW")
def test_project_adapter_blocks_parent_vanishing_during_fallback_revalidation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    scripts = project / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "episode.json").write_text("inside", encoding="utf-8")
    adapter = ProjectArtifactManifestAdapter(project, nofollow_supported=False)
    original_open = os.open
    moved_scripts = project / "removed-scripts"
    moved = False

    def move_parent_after_open(
        path: str | bytes | Path,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal moved
        fd = original_open(path, flags, mode, dir_fd=dir_fd)
        if not moved and dir_fd is not None and os.fsdecode(path) == "scripts":
            scripts.rename(moved_scripts)
            moved = True
        return fd

    monkeypatch.setattr("lib.artifacts.artifact_manifest.os.open", move_parent_after_open)

    observation = adapter.inspect_artifact("scripts/episode.json")

    assert moved
    assert not observation.present
    assert observation.blocker is not None
    assert observation.blocker.code == "artifact_unreadable"


@pytest.mark.skipif(os.name != "posix", reason="FIFO inspection uses POSIX nonblocking file flags")
def test_project_adapter_rejects_fifo_without_blocking(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    os.mkfifo(project / "artifact.fifo")
    manifest = ArtifactManifest(ProjectArtifactManifestAdapter(project))

    comparison = manifest.compare(
        ArtifactKey.episode_script(1),
        artifact_path="artifact.fifo",
        basis=ArtifactBasis.build("test/script", kind_version=1, inputs={"script_plan": "source"}),
    )

    assert comparison.status is ArtifactStatus.BLOCKED
    assert comparison.blocker is not None
    assert comparison.blocker.code == "artifact_not_regular_file"


@pytest.mark.skipif(os.name != "posix", reason="descriptor traversal is the POSIX storage path")
def test_project_adapter_reports_missing_posix_artifact_components(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    adapter = ProjectArtifactManifestAdapter(project)

    assert not adapter.inspect_artifact("missing/episode.json").present
    assert not adapter.inspect_artifact("episode.json").present


def test_project_adapter_hashes_content_only_through_the_explicit_snapshot_seam(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    content = b"formal-provider-input"
    (project / "episode.json").write_bytes(content)
    adapter = ProjectArtifactManifestAdapter(project)

    ordinary = adapter.inspect_artifact("episode.json")
    snapshot = adapter.inspect_artifact_content("episode.json")

    assert ordinary.present
    assert ordinary.content_digest is None
    assert snapshot.present
    assert snapshot.content_digest == hashlib.sha256(content).hexdigest()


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


@pytest.mark.skipif(os.name != "posix", reason="descriptor reads are the POSIX artifact inspection path")
def test_project_adapter_reports_posix_artifact_read_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "episode.json").write_text("{}", encoding="utf-8")
    adapter = ProjectArtifactManifestAdapter(project)

    def fail_read(_fd: int, _length: int) -> bytes:
        raise OSError("read failed")

    monkeypatch.setattr("lib.artifacts.artifact_manifest.os.read", fail_read)

    observation = adapter.inspect_artifact("episode.json")

    assert not observation.present
    assert observation.blocker is not None
    assert observation.blocker.code == "artifact_unreadable"


@pytest.mark.skipif(os.name != "posix", reason="runtime FIFO inspection uses POSIX nonblocking file flags")
@pytest.mark.parametrize("runtime_path", [MANIFEST_FILENAME, LOCK_FILENAME])
def test_project_adapter_rejects_runtime_fifo_without_blocking(tmp_path: Path, runtime_path: str) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "episode.json").write_text("{}", encoding="utf-8")
    os.mkfifo(project / runtime_path)
    try:
        result = subprocess.run(
            [sys.executable, "-c", _RUNTIME_FIFO_COMPARISON, str(project)],
            cwd=Path(__file__).resolve().parents[4],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"manifest comparison blocked on runtime FIFO: {runtime_path}")

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"status": "blocked", "blocker": "manifest_unreadable"}


def test_project_adapter_rejects_replaced_portable_project_root(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "episode.json").write_text("inside", encoding="utf-8")
    adapter = ProjectArtifactManifestAdapter(project)
    moved_project = tmp_path / "moved-project"
    project.rename(moved_project)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "episode.json").write_text("outside", encoding="utf-8")
    project.symlink_to(outside, target_is_directory=True)

    observation = adapter._inspect_artifact_portable("episode.json")

    assert not observation.present
    assert observation.blocker is not None
    assert observation.blocker.code == "artifact_symlink"
    with pytest.raises(ArtifactManifestError, match="project directory"):
        adapter.put_entry(
            ArtifactKey.episode_script(1),
            ArtifactManifestEntry(
                artifact_path="episode.json",
                basis_digest=ArtifactBasis.build("test/script", kind_version=1, inputs={}).digest,
            ),
        )
    assert (outside / "episode.json").read_text(encoding="utf-8") == "outside"
    assert not (outside / MANIFEST_FILENAME).exists()


def test_project_adapter_rejects_replaced_portable_project_root_identity(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    adapter = ProjectArtifactManifestAdapter(project)
    project.rename(tmp_path / "original-project")
    project.mkdir()

    observation = adapter._inspect_artifact_portable("missing.json")

    assert not observation.present
    assert observation.blocker is not None
    assert observation.blocker.code == "artifact_unreadable"
    with pytest.raises(ArtifactManifestError, match="changed after adapter initialization"):
        adapter._assert_portable_project_root_identity()


@pytest.mark.skipif(os.name != "posix", reason="opened directory identity is the POSIX replacement defense")
def test_project_adapter_rejects_replaced_posix_project_root_identity(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "episode.json").write_text("inside", encoding="utf-8")
    adapter = ProjectArtifactManifestAdapter(project)
    project.rename(tmp_path / "original-project")
    project.mkdir()
    (project / "episode.json").write_text("replacement", encoding="utf-8")

    observation = adapter.inspect_artifact("episode.json")

    assert not observation.present
    assert observation.blocker is not None
    assert observation.blocker.code == "artifact_unreadable"
    with pytest.raises(ArtifactManifestError, match="changed after adapter initialization"):
        adapter.put_entry(
            ArtifactKey.episode_script(1),
            ArtifactManifestEntry(
                artifact_path="episode.json",
                basis_digest=ArtifactBasis.build("test/script", kind_version=1, inputs={}).digest,
            ),
        )
    assert not (project / MANIFEST_FILENAME).exists()


@pytest.mark.skipif(os.name != "posix", reason="no-follow root descriptors bind POSIX adapter initialization")
def test_project_adapter_rejects_project_root_symlink_swap_during_initialization(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    original_project = tmp_path / "original-project"
    original_resolve = Path.resolve
    swapped = False

    def swap_then_resolve(path: Path, strict: bool = False) -> Path:
        nonlocal swapped
        if not swapped and path == project:
            project.rename(original_project)
            project.symlink_to(outside, target_is_directory=True)
            swapped = True
        return original_resolve(path, strict=strict)

    monkeypatch.setattr("lib.artifacts.artifact_manifest.Path.resolve", swap_then_resolve)

    with pytest.raises(ArtifactManifestError, match="changed during adapter initialization"):
        ProjectArtifactManifestAdapter(project)

    assert swapped
    assert not (outside / MANIFEST_FILENAME).exists()


@pytest.mark.skipif(os.name != "posix", reason="opened directory identity is the POSIX replacement defense")
def test_project_adapter_reports_unavailable_opened_posix_root(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    adapter = ProjectArtifactManifestAdapter(project)

    with pytest.raises(ArtifactManifestError, match="opened project directory is unavailable"):
        adapter._assert_open_project_root_identity(-1)


@pytest.mark.skipif(os.name != "posix", reason="Python link checks backstop platforms without O_NOFOLLOW")
def test_project_adapter_rejects_replaced_posix_project_root_symlink_without_no_follow(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "episode.json").write_text("inside", encoding="utf-8")
    adapter = ProjectArtifactManifestAdapter(project, nofollow_supported=False)
    original_project = tmp_path / "original-project"
    project.rename(original_project)
    project.symlink_to(original_project, target_is_directory=True)

    observation = adapter.inspect_artifact("episode.json")

    assert not observation.present
    assert observation.blocker is not None
    assert observation.blocker.code == "artifact_symlink"
    with pytest.raises(ArtifactManifestError, match="project directory is a symlink"):
        adapter.get_entry(ArtifactKey.episode_script(1))


def test_project_adapter_rejects_swapped_portable_parent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    scripts = project / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "episode.json").write_text("inside", encoding="utf-8")
    adapter = ProjectArtifactManifestAdapter(project)
    moved_scripts = project / "original-scripts"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "episode.json").write_text("outside", encoding="utf-8")
    original_open = os.open
    swapped = False

    def swap_parent_then_open(
        path: str | bytes | Path,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal swapped
        if not swapped and dir_fd is None and Path(os.fsdecode(path)) == scripts / "episode.json":
            scripts.rename(moved_scripts)
            scripts.symlink_to(outside, target_is_directory=True)
            swapped = True
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr("lib.artifacts.artifact_manifest.os.open", swap_parent_then_open)

    observation = adapter._inspect_artifact_portable("scripts/episode.json")

    assert swapped
    assert not observation.present
    assert observation.blocker is not None
    assert observation.blocker.code == "artifact_symlink"
    assert (outside / "episode.json").read_text(encoding="utf-8") == "outside"


@pytest.mark.skipif(os.name != "posix", reason="dir_fd anchors manifest storage to the opened POSIX root")
def test_project_adapter_keeps_manifest_write_on_opened_root_during_swap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "episode.json").write_text("inside", encoding="utf-8")
    adapter = ProjectArtifactManifestAdapter(project)
    original_identity = project.stat()
    original_open = os.open
    moved_project = tmp_path / "moved-project"
    outside = tmp_path / "outside"
    outside.mkdir()
    swapped = False

    def swap_root_then_open_lock(
        path: str | bytes | Path,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal swapped
        opens_target_lock = (
            dir_fd is not None
            and os.fsdecode(path) == LOCK_FILENAME
            and os.fstat(dir_fd).st_dev == original_identity.st_dev
            and os.fstat(dir_fd).st_ino == original_identity.st_ino
        )
        if not swapped and opens_target_lock:
            project.rename(moved_project)
            project.symlink_to(outside, target_is_directory=True)
            swapped = True
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr("lib.artifacts.artifact_manifest.os.open", swap_root_then_open_lock)

    assert ArtifactManifest(adapter).register(
        ArtifactKey.episode_script(1),
        artifact_path="episode.json",
        basis=ArtifactBasis.build("test/script", kind_version=1, inputs={"script_plan": "source"}),
    )

    assert swapped
    assert (moved_project / MANIFEST_FILENAME).is_file()
    assert not (outside / MANIFEST_FILENAME).exists()
    assert not (outside / LOCK_FILENAME).exists()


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


def test_project_adapter_rejects_portable_manifest_symlink_swap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "episode.json").write_text("{}", encoding="utf-8")
    adapter = ProjectArtifactManifestAdapter(project)
    manifest = ArtifactManifest(adapter)
    key = ArtifactKey.episode_script(1)
    basis = ArtifactBasis.build("test/script", kind_version=1, inputs={})
    assert manifest.register(key, artifact_path="episode.json", basis=basis)
    manifest_path = project / MANIFEST_FILENAME
    outside = tmp_path / "outside.json"
    outside.write_bytes(manifest_path.read_bytes())
    original_open = os.open
    swapped = False

    def swap_manifest_then_open(
        path: str | bytes | Path,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal swapped
        if not swapped and dir_fd is None and Path(os.fsdecode(path)) == manifest_path:
            manifest_path.rename(project / "original-manifest.json")
            manifest_path.symlink_to(outside)
            swapped = True
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr("lib.artifacts.artifact_manifest.os.open", swap_manifest_then_open)

    with pytest.raises(ArtifactManifestError, match="artifact manifest is a symlink"):
        adapter._load_unlocked(None)

    assert swapped


@pytest.mark.skipif(os.name != "posix", reason="Python identity checks backstop platforms without O_NOFOLLOW")
def test_project_adapter_rejects_manifest_symlink_swap_without_no_follow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "episode.json").write_text("{}", encoding="utf-8")
    adapter = ProjectArtifactManifestAdapter(project, nofollow_supported=False)
    manifest = ArtifactManifest(adapter)
    key = ArtifactKey.episode_script(1)
    basis = ArtifactBasis.build("test/script", kind_version=1, inputs={})
    assert manifest.register(key, artifact_path="episode.json", basis=basis)
    manifest_path = project / MANIFEST_FILENAME
    outside = tmp_path / "outside.json"
    outside.write_bytes(manifest_path.read_bytes())
    original_open = os.open
    swapped = False

    def swap_manifest_then_open(
        path: str | bytes | Path,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal swapped
        if not swapped and dir_fd is not None and os.fsdecode(path) == MANIFEST_FILENAME:
            manifest_path.rename(project / "original-manifest.json")
            manifest_path.symlink_to(outside)
            swapped = True
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr("lib.artifacts.artifact_manifest.os.open", swap_manifest_then_open)

    comparison = manifest.compare(key, artifact_path="episode.json", basis=basis)

    assert swapped
    assert comparison.status is ArtifactStatus.BLOCKED
    assert comparison.blocker is not None
    assert comparison.blocker.code == "manifest_unreadable"


@pytest.mark.skipif(os.name != "posix", reason="Python identity checks backstop platforms without O_NOFOLLOW")
def test_project_adapter_rejects_lock_symlink_swap_without_no_follow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "episode.json").write_text("{}", encoding="utf-8")
    adapter = ProjectArtifactManifestAdapter(project, nofollow_supported=False)
    manifest = ArtifactManifest(adapter)
    key = ArtifactKey.episode_script(1)
    basis = ArtifactBasis.build("test/script", kind_version=1, inputs={})
    assert manifest.register(key, artifact_path="episode.json", basis=basis)
    lock_path = project / LOCK_FILENAME
    outside = tmp_path / "outside.lock"
    outside.write_bytes(b"")
    original_open = os.open
    swapped = False

    def swap_lock_then_open(
        path: str | bytes | Path,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal swapped
        if not swapped and dir_fd is not None and os.fsdecode(path) == LOCK_FILENAME:
            lock_path.rename(project / "original-lock")
            lock_path.symlink_to(outside)
            swapped = True
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr("lib.artifacts.artifact_manifest.os.open", swap_lock_then_open)

    with pytest.raises(ArtifactManifestError, match="manifest lock"):
        adapter.delete_entry(key)

    assert swapped
    assert outside.read_bytes() == b""
    comparison = manifest.compare(key, artifact_path="episode.json", basis=basis)
    assert comparison.status is ArtifactStatus.BLOCKED
    assert comparison.blocker is not None
    assert comparison.blocker.code == "manifest_unreadable"


def test_project_adapter_revalidates_portable_manifest_identity(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "episode.json").write_text("{}", encoding="utf-8")
    adapter = ProjectArtifactManifestAdapter(project)
    key = ArtifactKey.episode_script(1)
    basis = ArtifactBasis.build("test/script", kind_version=1, inputs={})
    assert ArtifactManifest(adapter).register(key, artifact_path="episode.json", basis=basis)

    entries, raw = adapter._load_unlocked(None)

    assert raw is not None
    assert entries[key.encode()].basis_digest == basis.digest


@pytest.mark.parametrize("schema_version", [999, True, 1.0])
def test_project_adapter_reports_invalid_manifest_schema_version_as_blocked_without_reset(
    tmp_path: Path,
    schema_version: object,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "episode.json").write_text("{}", encoding="utf-8")
    malformed = json.dumps(
        {"entries": {}, "hash_algorithm": HASH_ALGORITHM, "schema_version": schema_version},
        separators=(",", ":"),
    ).encode()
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


def test_project_adapter_reports_oversized_manifest_integer_as_blocked_without_reset(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "episode.json").write_text("{}", encoding="utf-8")
    malformed = (
        b'{"entries":{},"hash_algorithm":"' + HASH_ALGORITHM.encode() + b'","schema_version":' + b"9" * 5000 + b"}"
    )
    manifest_path = project / MANIFEST_FILENAME
    manifest_path.write_bytes(malformed)
    manifest = ArtifactManifest(ProjectArtifactManifestAdapter(project))

    comparison = manifest.compare(
        ArtifactKey.episode_script(1),
        artifact_path="episode.json",
        basis=ArtifactBasis.build("test/script", kind_version=1, inputs={}),
    )

    assert comparison.status is ArtifactStatus.BLOCKED
    assert comparison.blocker is not None
    assert comparison.blocker.code == "manifest_unreadable"
    assert manifest_path.read_bytes() == malformed


def test_project_adapter_reports_recursive_encoded_key_as_blocked_without_reset(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "episode.json").write_text("{}", encoding="utf-8")
    nested_payload = ('["episode-script",' + "[" * 2000 + "0" + "]" * 2000 + "]").encode()
    encoded_key = "artifact-key-v1:" + base64.urlsafe_b64encode(nested_payload).decode().rstrip("=")
    malformed = json.dumps(
        {
            "entries": {
                encoded_key: {
                    "artifact_path": "episode.json",
                    "basis_digest": ArtifactBasis.build("test/script", kind_version=1, inputs={}).digest,
                }
            },
            "hash_algorithm": HASH_ALGORITHM,
            "schema_version": 1,
        },
        separators=(",", ":"),
    ).encode()
    manifest_path = project / MANIFEST_FILENAME
    manifest_path.write_bytes(malformed)
    manifest = ArtifactManifest(ProjectArtifactManifestAdapter(project))

    comparison = manifest.compare(
        ArtifactKey.episode_script(1),
        artifact_path="episode.json",
        basis=ArtifactBasis.build("test/script", kind_version=1, inputs={}),
    )

    assert comparison.status is ArtifactStatus.BLOCKED
    assert comparison.blocker is not None
    assert comparison.blocker.code == "manifest_unreadable"
    assert manifest_path.read_bytes() == malformed


@pytest.mark.parametrize("duplicate_location", ["top-level", "entry"])
def test_project_adapter_reports_duplicate_manifest_fields_as_blocked_without_reset(
    tmp_path: Path,
    duplicate_location: str,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "episode.json").write_text("{}", encoding="utf-8")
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
    malformed = malformed_text.encode("utf-8")
    manifest_path = project / MANIFEST_FILENAME
    manifest_path.write_bytes(malformed)
    manifest = ArtifactManifest(ProjectArtifactManifestAdapter(project))

    comparison = manifest.compare(key, artifact_path="episode.json", basis=basis)

    assert comparison.status is ArtifactStatus.BLOCKED
    assert comparison.blocker is not None
    assert comparison.blocker.code == "manifest_unreadable"
    with pytest.raises(ArtifactManifestError):
        manifest.register(key, artifact_path="episode.json", basis=basis)
    assert manifest_path.read_bytes() == malformed


def test_project_adapter_reports_excessive_manifest_nesting_as_blocked_without_reset(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "episode.json").write_text("{}", encoding="utf-8")
    malformed = b"[" * 2000 + b"]" * 2000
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


def test_project_adapter_content_digest_matches_visual_file_digest(tmp_path: Path) -> None:
    """Asset bytes hash identically through the adapter and through ``visual_file_digest``.

    The PNG signature already contains CRLF and ``0x1A``, so the two digests agree only when both
    sides read the file byte for byte.
    """
    project = tmp_path / "project"
    (project / "characters").mkdir(parents=True)
    image = project / "characters" / "江照.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"IHDR\r\n" * 3)

    snapshot = ProjectArtifactManifestAdapter(project).inspect_artifact_content("characters/江照.png")

    assert snapshot.present
    assert snapshot.content_digest == visual_file_digest(image) == hashlib.sha256(image.read_bytes()).hexdigest()


@pytest.mark.parametrize("inspection_path", ["posix", "portable"])
def test_project_adapter_streams_hashed_chunks_to_the_observer(tmp_path: Path, inspection_path: str) -> None:
    """``chunk_observer`` sees exactly the bytes hashed, chunk by chunk, so callers derive a second digest without buffering."""
    if inspection_path == "posix" and os.name != "posix":
        pytest.skip("descriptor traversal is the POSIX artifact inspection path")
    project = tmp_path / "project"
    project.mkdir()
    payload = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 8 * 1024
    (project / "sheet.png").write_bytes(payload)
    adapter = ProjectArtifactManifestAdapter(project)
    seen: list[bytes] = []

    if inspection_path == "posix":
        observation = adapter._inspect_artifact_posix(
            "sheet.png", include_content_digest=True, chunk_observer=seen.append
        )
    else:
        observation = adapter._inspect_artifact_portable(
            "sheet.png", include_content_digest=True, chunk_observer=seen.append
        )

    assert observation.present
    assert observation.content_bytes is None
    assert len(seen) > 1
    assert b"".join(seen) == payload
    assert observation.content_digest == hashlib.sha256(payload).hexdigest()


@pytest.mark.invariant
@pytest.mark.skipif(os.name != "posix", reason="batch_inspect caches POSIX dir_fd handles")
def test_batch_inspect_matches_direct_inspect_across_artifact_states() -> None:
    import tempfile

    from hypothesis import given
    from hypothesis import strategies as st

    states_strategy = st.tuples(
        st.sampled_from(("present", "missing_file", "missing_dir", "symlink_file", "symlink_dir")),
        st.sampled_from(("present", "missing_file", "missing_dir", "symlink_file", "symlink_dir")),
        st.sampled_from(("present", "missing_file", "missing_dir", "symlink_file", "symlink_dir")),
    )

    @given(states=states_strategy)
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


@pytest.mark.skipif(os.name != "posix", reason="batch_inspect caches POSIX dir_fd handles")
def test_batch_inspect_lifecycle_fd_cleanup_nesting_and_fallbacks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    (project / "videos").mkdir(parents=True)
    (project / "videos" / "E1U1.mp4").write_bytes(b"video-1")
    (project / "videos" / "E1U2.mp4").write_bytes(b"video-2")
    outside.mkdir()
    (outside / "secret.mp4").write_bytes(b"outside")
    (project / "bad_dir").symlink_to(outside, target_is_directory=True)

    from tests.integration.lib.content_read_support import observe_os_fds

    adapter = ProjectArtifactManifestAdapter(project)
    opened_fds: set[int] = set()
    observe_os_fds(monkeypatch, on_open=opened_fds.add, on_close=opened_fds.discard)

    with adapter.batch_inspect():
        assert adapter.inspect_artifact("videos/E1U1.mp4").present is True
        active_before_nested = set(opened_fds)
        assert active_before_nested
        with adapter.batch_inspect():
            assert adapter.inspect_artifact("videos/E1U2.mp4").present is True
        assert active_before_nested.issubset(opened_fds)
        blocked = adapter.inspect_artifact("bad_dir/secret.mp4")
        assert not blocked.present
        assert blocked.blocker is not None
        assert blocked.blocker.code == "artifact_symlink"
        assert not adapter.inspect_artifact("absent/file.mp4").present
    assert opened_fds == set()

    def _inspect_then_raise() -> None:
        with adapter.batch_inspect():
            assert adapter.inspect_artifact("videos/E1U1.mp4").present is True
            assert opened_fds
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        _inspect_then_raise()
    assert opened_fds == set()

    fallback_adapter = ProjectArtifactManifestAdapter(project, nofollow_supported=False)
    with fallback_adapter.batch_inspect():
        assert fallback_adapter.inspect_artifact("videos/E1U1.mp4").present is True
        assert opened_fds == set()
        blocked_fallback = fallback_adapter.inspect_artifact("bad_dir/secret.mp4")
        assert not blocked_fallback.present
        assert blocked_fallback.blocker is not None
        assert blocked_fallback.blocker.code == "artifact_symlink"
    assert opened_fds == set()

    moved = tmp_path / "moved-project"
    project.rename(moved)
    project.symlink_to(outside, target_is_directory=True)
    with adapter.batch_inspect():
        assert opened_fds == set()
        swapped_obs = adapter.inspect_artifact("videos/E1U1.mp4")
        assert not swapped_obs.present
        assert swapped_obs.blocker is not None
    assert opened_fds == set()


def test_put_entry_skips_full_serialization_and_rewrite_when_entry_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lib.artifacts.manifest_storage as manifest_storage_mod

    project = tmp_path / "project"
    (project / "videos").mkdir(parents=True)
    (project / "videos" / "E1S01.mp4").write_bytes(b"video-bytes")
    adapter = ProjectArtifactManifestAdapter(project)
    key = ArtifactKey.episode_video(1, "E1S01")
    entry = ArtifactManifestEntry(
        artifact_path="videos/E1S01.mp4",
        basis_digest=ArtifactBasis.build("video", kind_version=1, inputs={"episode": 1}).digest,
    )
    assert adapter.put_entry(key, entry) is True

    manifest_path = project / MANIFEST_FILENAME
    stat_before = manifest_path.stat()
    bytes_before = manifest_path.read_bytes()

    serialize_calls = 0
    real_serialize = manifest_storage_mod.serialize_manifest

    def counting_serialize(entries):
        nonlocal serialize_calls
        serialize_calls += 1
        return real_serialize(entries)

    monkeypatch.setattr(manifest_storage_mod, "serialize_manifest", counting_serialize)

    assert adapter.put_entry(key, entry) is False
    assert serialize_calls == 0
    stat_after = manifest_path.stat()
    assert (stat_after.st_ino, stat_after.st_mtime_ns) == (stat_before.st_ino, stat_before.st_mtime_ns)
    assert manifest_path.read_bytes() == bytes_before

    updated_entry = ArtifactManifestEntry(
        artifact_path="videos/E1S01.mp4",
        basis_digest=ArtifactBasis.build("video", kind_version=1, inputs={"episode": 2}).digest,
    )
    assert adapter.put_entry(key, updated_entry) is True
    assert serialize_calls == 1
    assert adapter.get_entry(key) == updated_entry


def test_put_entry_canonicalizes_valid_noncanonical_manifest_before_fast_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lib.artifacts.manifest_storage as manifest_storage_mod

    project = tmp_path / "project"
    (project / "videos").mkdir(parents=True)
    (project / "videos" / "E1S01.mp4").write_bytes(b"video-bytes")
    adapter = ProjectArtifactManifestAdapter(project)
    key = ArtifactKey.episode_video(1, "E1S01")
    entry = ArtifactManifestEntry(
        artifact_path="videos/E1S01.mp4",
        basis_digest=ArtifactBasis.build("video", kind_version=1, inputs={"episode": 1}).digest,
    )
    assert adapter.put_entry(key, entry) is True

    manifest_path = project / MANIFEST_FILENAME
    canonical_bytes = manifest_path.read_bytes()
    compact_bytes = json.dumps(json.loads(canonical_bytes), separators=(",", ":")).encode("utf-8")
    assert compact_bytes != canonical_bytes
    manifest_path.write_bytes(compact_bytes)

    # First put on noncanonical compact JSON must canonicalize and return True.
    assert adapter.put_entry(key, entry) is True
    assert manifest_path.read_bytes() == canonical_bytes

    # Subsequent unchanged put on canonical bytes takes the O(1) fast path without full serialization.
    serialize_calls = 0
    real_serialize = manifest_storage_mod.serialize_manifest

    def counting_serialize(entries):
        nonlocal serialize_calls
        serialize_calls += 1
        return real_serialize(entries)

    monkeypatch.setattr(manifest_storage_mod, "serialize_manifest", counting_serialize)
    assert adapter.put_entry(key, entry) is False
    assert serialize_calls == 0
