"""剪映草稿打包流式复制：O(1) 内存上限与压缩方式保真。"""

import hashlib
import json
import os
import tracemalloc
import zipfile
from pathlib import Path

from lib.jianying_draft.archive import (
    ASSETS_DIR,
    ASSETS_PLACEHOLDER,
    CONTENT_NAME,
    DRAFT_DIR,
    INDEX_FORMAT,
    INDEX_NAME,
    META_NAME,
    package_jianying_draft,
)


def test_package_jianying_draft_streams_bundled_assets_with_constant_ram_and_compression(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    draft_zip = tmp_path / "draft_artifact.zip"
    output_zip = tmp_path / "packaged.zip"

    # 24 MiB incompressible bundled video + 2 MiB compressible bundled WAV
    video_chunk = os.urandom(1024 * 1024)
    video_hasher = hashlib.sha256()
    wav_payload = b"\x00\x01" * (1024 * 1024)

    with zipfile.ZipFile(draft_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            INDEX_NAME,
            json.dumps(
                {
                    "format": INDEX_FORMAT,
                    "duration_us": 5_000_000,
                    "assets": {
                        "bundled_clip.mp4": {"bundled": True},
                        "bundled_tone.wav": {"bundled": True},
                    },
                }
            ),
        )
        zf.writestr(
            f"{DRAFT_DIR}/{CONTENT_NAME}",
            json.dumps(
                {
                    "materials": {
                        "videos": [{"path": f"{ASSETS_PLACEHOLDER}/bundled_clip.mp4"}],
                        "audios": [{"path": f"{ASSETS_PLACEHOLDER}/bundled_tone.wav"}],
                    }
                }
            ),
        )
        zf.writestr(f"{DRAFT_DIR}/{META_NAME}", json.dumps({"tm_duration": 0}))

        vid_info = zipfile.ZipInfo(f"{ASSETS_DIR}/bundled_clip.mp4")
        vid_info.compress_type = zipfile.ZIP_STORED
        with zf.open(vid_info, "w") as out:
            for i in range(24):
                block = bytes([i]) + video_chunk[1:]
                video_hasher.update(block)
                out.write(block)
        zf.writestr(f"{ASSETS_DIR}/bundled_tone.wav", wav_payload, compress_type=zipfile.ZIP_DEFLATED)

    expected_video_digest = video_hasher.hexdigest()

    tracemalloc.start()
    try:
        package_jianying_draft(
            draft_zip,
            project_dir=project_dir,
            draft_root="/Users/me/JianyingPro Drafts",
            draft_name="StreamDraft",
            jianying_version="6",
            output=output_zip,
        )
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    # Streaming in 1 MiB chunks should stay well below the 24 MiB asset size.
    assert peak_bytes < 8 * 1024 * 1024, (
        f"Expected constant RAM streaming, saw peak {peak_bytes / (1024 * 1024):.2f} MiB"
    )

    with zipfile.ZipFile(output_zip) as packed:
        vid_entry = packed.getinfo("StreamDraft/assets/bundled_clip.mp4")
        wav_entry = packed.getinfo("StreamDraft/assets/bundled_tone.wav")
        assert vid_entry.compress_type == zipfile.ZIP_STORED
        assert wav_entry.compress_type == zipfile.ZIP_DEFLATED
        assert wav_entry.compress_size < wav_entry.file_size

        actual_hasher = hashlib.sha256()
        with packed.open(vid_entry, "r") as stream:
            while chunk := stream.read(1024 * 1024):
                actual_hasher.update(chunk)
        assert actual_hasher.hexdigest() == expected_video_digest
        assert packed.read(wav_entry) == wav_payload

        content = json.loads(packed.read("StreamDraft/draft_info.json"))
        assert (
            content["materials"]["videos"][0]["path"]
            == "/Users/me/JianyingPro Drafts/StreamDraft/assets/bundled_clip.mp4"
        )
        meta = json.loads(packed.read("StreamDraft/draft_meta_info.json"))
        assert meta["tm_duration"] == 5_000_000
