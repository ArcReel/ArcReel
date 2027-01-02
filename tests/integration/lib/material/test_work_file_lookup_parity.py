"""Targeted O(log N) remote work-file lookup parity and batching tests."""

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from lib.artifacts.sqlite_history import SQLiteHistory
from lib.material import work_files
from lib.material.storage import ObjectLocator


def _storage_record(key: str, *, connection_id: int = 1, bucket: str = "parity-bucket") -> dict[str, object]:
    return ObjectLocator(connection_id, bucket, key).to_record()


def _remote_version(
    version: int,
    file_rel: str,
    seed: str,
    *,
    remote: bool = True,
    malformed_storage: bool = False,
) -> dict[str, object]:
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    record: dict[str, object] = {
        "version": version,
        "file": file_rel,
        "content_version_id": f"cv-{seed}",
        "content_digest": digest,
        "created_at": f"2026-01-0{min(version, 9)}T00:00:00+00:00",
    }
    if malformed_storage:
        record["storage"] = {"connection_id": "bad"}
    elif remote:
        record["storage"] = _storage_record(f"arcreel-materials/sha256/{digest[:2]}/{digest}.png")
    return record


def test_targeted_lookup_matches_full_locked_work_files_across_all_path_types(tmp_path: Path) -> None:
    """Differential parity: find_remote_work_file, find_remote_work_files, and _fetch_candidate match _locked_work_files."""
    project_dir = tmp_path / "demo"
    project_dir.mkdir(parents=True)

    project_json = {
        "characters": {
            "Alice": {"description": "hero", "character_sheet": "characters/Alice.png"},
            "Bob": {"description": "custom ext", "character_sheet": "characters/Bob.jpg"},
            "UnsetChar": {"description": "empty sheet", "character_sheet": ""},
            "LocalChar": {"description": "local only", "character_sheet": "characters/LocalChar.png"},
            "SharedOwnerA": {"description": "shared A", "character_sheet": "characters/Shared.webp"},
        },
        "scenes": {
            "Hall": {"description": "hall", "scene_sheet": "scenes/Hall.png"},
        },
        "props": {
            "Sword": {"description": "sword", "prop_sheet": "props/Sword.webp"},
            "SharedOwnerB": {"description": "shared B", "character_sheet": "", "prop_sheet": "characters/Shared.webp"},
        },
        "products": {
            "Mug": {"description": "mug", "product_sheet": "./products/Mug.jpeg"},
        },
    }
    (project_dir / "project.json").write_text(json.dumps(project_json), encoding="utf-8")

    history = {
        "characters": {
            "Alice": {
                "current_version": 2,
                "versions": [
                    _remote_version(1, "versions/characters/Alice_v1_20260101.png", "alice-v1"),
                    _remote_version(2, "versions/characters/Alice_v2_20260102.png", "alice-v2"),
                ],
            },
            "Bob": {
                "current_version": 1,
                "versions": [_remote_version(1, "versions/characters/Bob_v1_20260101.png", "bob-v1")],
            },
            "UnsetChar": {
                "current_version": 1,
                "versions": [_remote_version(1, "versions/characters/UnsetChar_v1_20260101.png", "unset-v1")],
            },
            "LocalChar": {
                "current_version": 1,
                "versions": [
                    _remote_version(1, "versions/characters/LocalChar_v1_20260101.png", "local-v1", remote=False)
                ],
            },
            "MalformedChar": {
                "current_version": 1,
                "versions": [
                    _remote_version(
                        1, "versions/characters/MalformedChar_v1_20260101.png", "malformed-v1", malformed_storage=True
                    )
                ],
            },
            "SharedOwnerA": {
                "current_version": 1,
                "versions": [_remote_version(1, "versions/characters/SharedOwnerA_v1_20260101.png", "shared-a")],
            },
        },
        "scenes": {
            "Hall": {
                "current_version": 1,
                "versions": [_remote_version(1, "versions/scenes/Hall_v1_20260101.png", "hall-v1")],
            }
        },
        "props": {
            "Sword": {
                "current_version": 1,
                "versions": [_remote_version(1, "versions/props/Sword_v1_20260101.png", "sword-v1")],
            },
            "SharedOwnerB": {
                "current_version": 1,
                "versions": [_remote_version(1, "versions/props/SharedOwnerB_v1_20260101.png", "shared-b")],
            },
        },
        "products": {
            "Mug": {
                "current_version": 1,
                "versions": [_remote_version(1, "versions/products/Mug_v1_20260101.png", "mug-v1")],
            }
        },
        "storyboards": {
            "E01S01": {
                "current_version": 2,
                "versions": [
                    _remote_version(1, "versions/storyboards/E01S01_v1_20260101.png", "sb-v1"),
                    _remote_version(2, "versions/storyboards/E01S01_v2_20260102.png", "sb-v2"),
                ],
            }
        },
        "end_frames": {
            "E01S01": {
                "current_version": 1,
                "versions": [_remote_version(1, "versions/end_frames/E01S01_v1_20260101.png", "ef-v1")],
            },
            "E01S02": {
                "current_version": 1,
                "versions": [_remote_version(1, "versions/end_frames/E01S02_v1_20260101.png", "ef-shadowed")],
            },
        },
        "videos": {
            "E01S01": {
                "current_version": 1,
                "versions": [_remote_version(1, "versions/videos/E01S01_v1_20260101.mp4", "vid-v1")],
            }
        },
        "character_derivatives": {
            "Alice/battle": {
                "current_version": 1,
                "versions": [_remote_version(1, "versions/characters/derivatives/Alice/battle_v1.png", "cd-v1")],
            }
        },
        "scene_derivatives": {
            "Hall/night": {
                "current_version": 1,
                "versions": [_remote_version(1, "versions/scenes/derivatives/Hall/night_v1.png", "sd-v1")],
            }
        },
        "character_views": {
            "Alice/closeup/front": {
                "current_version": 1,
                "versions": [_remote_version(1, "versions/characters/views/Alice/closeup/front_v1.png", "cv-v1")],
            }
        },
        "grids": {
            "G01": {
                "current_version": 1,
                "versions": [_remote_version(1, "versions/grids/G01_v1.png", "grid-v1")],
            }
        },
        "reference_videos": {
            "R01": {
                "current_version": 1,
                "versions": [_remote_version(1, "versions/reference_videos/R01_v1.mp4", "rv-v1")],
            }
        },
        "audio": {
            "SEG01": {
                "current_version": 1,
                "versions": [_remote_version(1, "versions/audio/SEG01_v1.wav", "aud-v1")],
            }
        },
    }

    store = SQLiteHistory(project_dir)
    store.create(history)

    remote_loc_digest = hashlib.sha256(b"media-loc-remote").hexdigest()
    store.put_media_locator(
        "characters/refs/Alice.png",
        digest=remote_loc_digest,
        extension=".png",
        stored=ObjectLocator(
            1, "parity-bucket", f"arcreel-materials/sha256/{remote_loc_digest[:2]}/{remote_loc_digest}.png"
        ),
    )
    local_loc_digest = hashlib.sha256(b"media-loc-local").hexdigest()
    store.put_media_locator(
        "style_reference.png",
        digest=local_loc_digest,
        extension=".png",
        stored=None,
    )
    # Manually insert a local-only media_locator that shadows a versioned end_frame formal path
    # to verify exact precedence parity with _sqlite_work_files.
    shadow_digest = hashlib.sha256(b"shadow-local").hexdigest()
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute(
            "INSERT INTO media_locator(path,content_id,digest,extension,storage,updated_at) VALUES (?,?,?,?,?,?)",
            ("end_frames/scene_E01S02.png", "cid-shadow", shadow_digest, ".png", None, "2026-01-01T00:00:00+00:00"),
        )

    full_index: dict[str, work_files.RemoteWorkFile] = {}
    for item in work_files._locked_work_files(project_dir):
        full_index.setdefault(item.path, item)

    probe_relatives = [
        *full_index.keys(),
        "characters/Alice.png",
        "characters/Bob.jpg",
        "characters/Bob.png",
        "characters/UnsetChar.png",
        "characters/LocalChar.png",
        "characters/MalformedChar.png",
        "characters/Shared.webp",
        "scenes/Hall.png",
        "props/Sword.webp",
        "products/Mug.jpeg",
        "storyboards/scene_E01S01.png",
        "end_frames/scene_E01S01.png",
        "end_frames/scene_E01S02.png",
        "videos/scene_E01S01.mp4",
        "characters/derivatives/Alice/battle.png",
        "scenes/derivatives/Hall/night.png",
        "characters/views/Alice/closeup/front.png",
        "grids/G01.png",
        "reference_videos/R01.mp4",
        "audio/segment_SEG01.wav",
        "versions/characters/Alice_v1_20260101.png",
        "versions/characters/Alice_v2_20260102.png",
        "versions/storyboards/E01S01_v1_20260101.png",
        "versions/characters/LocalChar_v1_20260101.png",
        "versions/characters/MalformedChar_v1_20260101.png",
        "characters/refs/Alice.png",
        "style_reference.png",
        "missing/nonexistent.png",
    ]
    project_stat = project_dir.stat()

    for rel in dict.fromkeys(probe_relatives):
        expected = full_index.get(rel)
        found = work_files.find_remote_work_file(project_dir / rel)
        assert (found[1] if found is not None else None) == expected, f"find_remote_work_file mismatch for {rel}"
        if found is not None:
            assert found[0] == project_dir
        candidate = work_files._fetch_candidate(project_dir, project_stat, rel)
        assert candidate == expected, f"_fetch_candidate mismatch for {rel}"

    # Batch lookup matches single lookup including duplicate and out-of-project paths.
    outside_path = tmp_path / "outside.png"
    batch_paths = [project_dir / rel for rel in dict.fromkeys(probe_relatives)] + [
        project_dir / "characters/Alice.png",
        outside_path,
    ]
    batch_results = work_files.find_remote_work_files(batch_paths)
    assert batch_results[outside_path] is None
    for rel in dict.fromkeys(probe_relatives):
        expected = full_index.get(rel)
        hit = batch_results[project_dir / rel]
        assert (hit[1] if hit is not None else None) == expected

    # Mutating project.json sheet path immediately reflects in targeted lookup.
    project_json["characters"]["Bob"]["character_sheet"] = "characters/Bob.webp"
    (project_dir / "project.json").write_text(json.dumps(project_json), encoding="utf-8")
    assert work_files.find_remote_work_file(project_dir / "characters/Bob.jpg") is None
    updated_bob = work_files.find_remote_work_file(project_dir / "characters/Bob.webp")
    assert updated_bob is not None
    assert updated_bob[1].resource_id == "Bob"
    assert updated_bob[1].formal is True


def test_find_remote_work_file_legacy_versions_json_fallback(tmp_path: Path) -> None:
    """Legacy projects using versions/versions.json (without SQLite) keep exact parity."""
    project_dir = tmp_path / "legacy"
    (project_dir / "versions").mkdir(parents=True)
    (project_dir / "project.json").write_text(
        json.dumps({"characters": {"Alice": {"character_sheet": "characters/Alice.png"}}}),
        encoding="utf-8",
    )
    history = {
        "characters": {
            "Alice": {
                "current_version": 1,
                "versions": [_remote_version(1, "versions/characters/Alice_v1.png", "legacy-alice")],
            }
        }
    }
    (project_dir / "versions" / "versions.json").write_text(json.dumps(history), encoding="utf-8")

    found_formal = work_files.find_remote_work_file(project_dir / "characters/Alice.png")
    found_snap = work_files.find_remote_work_file(project_dir / "versions/characters/Alice_v1.png")
    assert found_formal is not None
    assert found_formal[1].formal is True
    assert found_snap is not None
    assert found_snap[1].formal is False
    assert work_files.find_remote_work_file(project_dir / "characters/Missing.png") is None
