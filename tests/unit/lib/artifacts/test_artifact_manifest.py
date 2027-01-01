import json
import unicodedata

import pytest

from lib.artifacts.artifact_manifest import (
    ArtifactBasis,
    ArtifactBasisDescriptor,
    ArtifactKey,
    ArtifactKind,
    ArtifactManifest,
    ArtifactManifestEntry,
    ArtifactManifestError,
    ArtifactStatus,
    InMemoryArtifactManifestAdapter,
)
from lib.artifacts.manifest_types import encode_artifact_key_parts, parse_manifest


@pytest.mark.parametrize(
    "key",
    [
        ArtifactKey.asset_sheet("character", "阿黎:/%"),
        ArtifactKey.asset_sheet("scene", "屋顶"),
        ArtifactKey.asset_sheet("prop", "钥匙"),
        ArtifactKey.asset_sheet("product", "咖啡豆"),
        ArtifactKey.episode_script_plan(12),
        ArtifactKey.episode_script(12),
        ArtifactKey.episode_grid(12, "group:/一"),
        ArtifactKey.episode_storyboard(12, "E12S03:/"),
        ArtifactKey.episode_video(12, "unit:/3"),
        ArtifactKey.episode_audio(12, "segment:/3"),
        ArtifactKey.episode_subtitle(12, "segment:/3", "use_tts"),
        ArtifactKey.episode_presentation(12, "segment:/3", "post_production"),
        ArtifactKey.episode_final_cut(12, "tl-0a1b2c3d", "without_narration", "no_subtitles"),
        ArtifactKey.project_bgm("bgm-0a1b2c3d"),
    ],
)
def test_artifact_key_round_trips_without_display_string_parsing(key: ArtifactKey) -> None:
    encoded = key.encode()

    assert encoded.startswith("artifact-key-v1:")
    assert ArtifactKey.decode(encoded) == key


@pytest.mark.parametrize(
    ("kind", "components"),
    [
        ("episode-subtitle", (1, "E1S01", [])),
        ("episode-final-cut", (1, "tl-0a1b2c3d", {}, "no_subtitles")),
        ("episode-final-cut", (1, "tl-0a1b2c3d", "with_narration", [])),
        ("episode-jianying-draft", (1, "tl-0a1b2c3d", {})),
    ],
)
def test_manifest_rejects_container_key_components(kind: str, components: tuple[object, ...]) -> None:
    key = encode_artifact_key_parts(kind, components)
    raw = json.dumps({"schema_version": 1, "hash_algorithm": "sha256-v1", "entries": {key: {}}})

    with pytest.raises(ArtifactManifestError, match="invalid key"):
        parse_manifest(raw.encode())


def test_asset_sheet_key_uses_the_asset_name_equality_coordinate() -> None:
    nfc_name = unicodedata.normalize("NFC", "Hiếu")
    nfd_name = unicodedata.normalize("NFD", nfc_name)

    canonical = ArtifactKey.asset_sheet("character", nfc_name)
    from_nfd_factory = ArtifactKey.asset_sheet("character", nfd_name)
    from_nfd_constructor = ArtifactKey(ArtifactKind.ASSET_SHEET, ("character", nfd_name))
    from_whitespace_factory = ArtifactKey.asset_sheet("character", f" {nfc_name} ")
    from_whitespace_constructor = ArtifactKey(ArtifactKind.ASSET_SHEET, ("character", f" {nfd_name} "))

    assert nfc_name != nfd_name
    assert from_nfd_factory == canonical
    assert from_nfd_constructor == canonical
    assert from_whitespace_factory == canonical
    assert from_whitespace_constructor == canonical
    assert ArtifactKey.decode(canonical.encode()) == canonical


def test_manifest_does_not_apply_an_old_path_claim_to_a_new_pointer() -> None:
    old_path = "storyboards/scene_E1S01.png"
    new_path = "storyboards/scene_E1S01_first.png"
    adapter = InMemoryArtifactManifestAdapter(artifacts={old_path, new_path})
    manifest = ArtifactManifest(adapter)
    key = ArtifactKey.episode_storyboard(1, "E1S01")
    basis = ArtifactBasis.build("test/storyboard", kind_version=1, inputs={"prompt": "rain"})
    manifest.register(key, artifact_path=old_path, basis=basis)

    comparison = manifest.compare_entry(
        key,
        artifact_path=new_path,
        expected=ArtifactManifestEntry(artifact_path=new_path, basis_digest=basis.digest),
    )

    assert comparison.status is ArtifactStatus.MISSING
    assert not comparison.usable


def test_complete_snapshot_cas_does_not_overwrite_an_unexpected_claim() -> None:
    first_key = ArtifactKey.episode_script(1)
    second_key = ArtifactKey.episode_script(2)
    first_entry = ArtifactManifestEntry("scripts/episode_1.json", "sha256-v1:" + "a" * 64)
    second_entry = ArtifactManifestEntry("scripts/episode_2.json", "sha256-v1:" + "b" * 64)
    adapter = InMemoryArtifactManifestAdapter()
    adapter.put_entry(first_key, first_entry)
    expected = adapter.snapshot_entries()
    adapter.put_entry(second_key, second_entry)

    assert not adapter.replace_snapshot_if_matches_atomically(expected=expected, replacement={})
    assert adapter.snapshot_entries() == {
        first_key: first_entry,
        second_key: second_entry,
    }
    assert adapter.replace_snapshot_if_matches_atomically(
        expected=adapter.snapshot_entries(),
        replacement=expected,
    )
    assert adapter.snapshot_entries() == expected


def test_manifest_rekey_plan_restores_both_keys_after_a_write_then_failure(monkeypatch) -> None:
    old_key = ArtifactKey.asset_sheet("character", "角色A")
    new_key = ArtifactKey.asset_sheet("character", "主角甲")
    old_entry = ArtifactManifestEntry("characters/角色A.png", "sha256-v1:" + "a" * 64)
    adapter = InMemoryArtifactManifestAdapter()
    adapter.put_entry(old_key, old_entry)
    plan = ArtifactManifest(adapter).plan_entry_rekey(old_key, new_key)
    original_replace = adapter.replace_entries_if_matches_atomically
    calls = 0

    def _write_then_fail(*, expected, replacements):
        nonlocal calls
        calls += 1
        changed = original_replace(expected=expected, replacements=replacements)
        if calls == 1:
            raise OSError("manifest write failed")
        return changed

    monkeypatch.setattr(adapter, "replace_entries_if_matches_atomically", _write_then_fail)

    with pytest.raises(OSError, match="manifest write failed"):
        plan.commit()

    assert adapter.get_entry(old_key) == old_entry
    assert adapter.get_entry(new_key) is None


def test_transactional_descriptor_registration_preserves_original_and_rollback_failures(monkeypatch) -> None:
    path = "videos/scene_E1S01.mp4"
    adapter = InMemoryArtifactManifestAdapter(artifacts={path})
    manifest = ArtifactManifest(adapter)
    key = ArtifactKey.episode_video(1, "E1S01")
    old = ArtifactBasis.build("test/video", kind_version=1, inputs={"source": "old"})
    new = ArtifactBasis.build("test/video", kind_version=1, inputs={"source": "new"})
    manifest.register(key, artifact_path=path, basis=old)
    original_put = adapter.put_entry
    original_error = RuntimeError("manifest write failed")
    rollback_error = OSError("manifest rollback failed")
    calls = 0

    def _fail_write_and_rollback(write_key, entry):
        nonlocal calls
        calls += 1
        if calls == 1:
            original_put(write_key, entry)
            raise original_error
        raise rollback_error

    monkeypatch.setattr(adapter, "put_entry", _fail_write_and_rollback)

    with pytest.raises(RuntimeError, match="rollback was incomplete") as exc_info:
        manifest.register_descriptor_transactionally(
            key,
            artifact_path=path,
            basis=ArtifactBasisDescriptor.from_basis(new),
        )

    assert exc_info.value.__cause__ is rollback_error
    assert rollback_error.__cause__ is original_error


@pytest.mark.parametrize(
    ("artifact_path", "inputs"),
    [
        (".. /outside.json", {}),
        (". /episode.json", {}),
        ("scripts /episode.json", {}),
        (".arcreel_artifacts.json::$DATA", {}),
        ("episode.json:preview", {}),
        (".ARCREEL_ARTIFACTS.JSON", {"script_plan": "source"}),
        (".arcreel_artifacts.json.", {"script_plan": "source"}),
        (".artifact_manifest.lock ", {"script_plan": "source"}),
    ],
)
def test_manifest_blocks_invalid_windows_components_and_runtime_aliases(artifact_path: str, inputs: dict) -> None:
    manifest = ArtifactManifest(InMemoryArtifactManifestAdapter())

    comparison = manifest.compare(
        ArtifactKey.episode_script(1),
        artifact_path=artifact_path,
        basis=ArtifactBasis.build("test/script", kind_version=1, inputs=inputs),
    )

    assert comparison.status is ArtifactStatus.BLOCKED
    assert comparison.blocker is not None
    assert comparison.blocker.code == "artifact_path_invalid"
