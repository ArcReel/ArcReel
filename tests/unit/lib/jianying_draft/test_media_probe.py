"""剪映草稿轻量媒体头探测与未打包暂存优化的单元测试（不启动子进程）。"""

import json
import struct
import wave
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from lib.jianying_draft.archive import (
    ASSETS_DIR,
    ASSETS_PLACEHOLDER,
    CONTENT_NAME,
    DRAFT_DIR,
    INDEX_NAME,
    JianyingDraftArchiveError,
    verify_jianying_draft,
    write_jianying_draft,
)
from lib.jianying_draft.media_probe import (
    ProbedAudioMedia,
    ProbedVideoMedia,
    probe_audio_media,
    probe_video_media,
)
from lib.jianying_draft.placement import DraftPlacement, PlacedClip, PlacedNarration

_IDENTITY_MATRIX = (0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)
_ROT90_MATRIX = (0, 0x10000, 0, -0x10000, 0, 0, 0, 0, 0x40000000)


def _box(box_type: bytes, payload: bytes, *, largesize: bool = False) -> bytes:
    if largesize:
        return struct.pack(">I4sQ", 1, box_type, 16 + len(payload)) + payload
    return struct.pack(">I4s", 8 + len(payload), box_type) + payload


def _mvhd(timescale: int, duration: int, *, version: int = 0) -> bytes:
    if version == 0:
        body = struct.pack(">B3sIIII", 0, b"\x00\x00\x00", 0, 0, timescale, duration) + b"\x00" * 80
    else:
        body = struct.pack(">B3sQQIQ", 1, b"\x00\x00\x00", 0, 0, timescale, duration) + b"\x00" * 80
    return _box(b"mvhd", body)


def _tkhd(
    duration: int,
    width: int,
    height: int,
    *,
    version: int = 0,
    matrix: tuple[int, ...] = _IDENTITY_MATRIX,
    width_frac: int = 0,
) -> bytes:
    if version == 0:
        head = struct.pack(">B3sIIIII", 0, b"\x00\x00\x03", 0, 0, 1, 0, duration)
    else:
        head = struct.pack(">B3sQQIIQ", 1, b"\x00\x00\x03", 0, 0, 1, 0, duration)
    mid = b"\x00" * 16 + struct.pack(">9i", *matrix)
    dims = struct.pack(">II", (width << 16) | width_frac, height << 16)
    return _box(b"tkhd", head + mid + dims)


def _hdlr(handler: bytes) -> bytes:
    return _box(b"hdlr", b"\x00" * 8 + handler + b"\x00" * 13)


def _video_stsd(width: int, height: int) -> bytes:
    entry = b"\x00" * 24 + struct.pack(">HH", width, height) + b"\x00" * 4
    sample_entry = _box(b"avc1", entry)
    return _box(b"stsd", struct.pack(">B3sI", 0, b"\x00\x00\x00", 1) + sample_entry)


def _build_synthetic_mp4(
    *,
    width: int = 1280,
    height: int = 720,
    stsd_size: tuple[int, int] | None = None,
    timescale: int = 1000,
    duration: int = 2500,
    version: int = 0,
    largesize_mdat: bool = False,
    matrix: tuple[int, ...] = _IDENTITY_MATRIX,
    width_frac: int = 0,
    include_video: bool = True,
    include_audio: bool = False,
    fragmented: bool = False,
) -> bytes:
    ftyp = _box(b"ftyp", b"isom\x00\x00\x02\x00isommp41")
    mdat = _box(b"mdat", b"\x00" * 16, largesize=largesize_mdat)
    moov_children = [_mvhd(timescale, duration, version=version)]
    if include_audio:
        audio_mdia = _box(b"mdia", _hdlr(b"soun"))
        moov_children.append(_box(b"trak", _tkhd(duration, 0, 0, version=version) + audio_mdia))
    if include_video:
        sw, sh = stsd_size or (width, height)
        stbl = _box(b"stbl", _video_stsd(sw, sh))
        minf = _box(b"minf", stbl)
        mdia = _box(b"mdia", _hdlr(b"vide") + minf)
        moov_children.append(
            _box(b"trak", _tkhd(duration, width, height, version=version, matrix=matrix, width_frac=width_frac) + mdia)
        )
    if fragmented:
        moov_children.append(_box(b"mvex", b"\x00" * 8))
    moov = _box(b"moov", b"".join(moov_children))
    return ftyp + mdat + moov


def _write_wav(path: Path, *, seconds: float, rate: int = 16000) -> None:
    frames = round(seconds * rate)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x00\x00" * frames)


def test_probe_mp4_handles_v0_v1_largesize_and_audio_first_tracks(tmp_path: Path) -> None:
    v0 = tmp_path / "v0.mp4"
    v0.write_bytes(_build_synthetic_mp4(width=1920, height=1080, timescale=90000, duration=135000, include_audio=True))
    assert probe_video_media(v0) == ProbedVideoMedia("video", 1920, 1080, 1_500_000)

    v1 = tmp_path / "v1_large.mp4"
    v1.write_bytes(
        _build_synthetic_mp4(width=720, height=1280, timescale=1000, duration=3250, version=1, largesize_mdat=True)
    )
    assert probe_video_media(v1) == ProbedVideoMedia("video", 720, 1280, 3_250_000)


def test_probe_mp4_returns_none_for_rotated_anamorphic_fragmented_or_corrupt_files(tmp_path: Path) -> None:
    rotated = tmp_path / "rotated.mp4"
    rotated.write_bytes(_build_synthetic_mp4(matrix=_ROT90_MATRIX))
    assert probe_video_media(rotated) is None

    anamorphic = tmp_path / "anamorphic.mp4"
    anamorphic.write_bytes(_build_synthetic_mp4(width=640, height=360, stsd_size=(320, 360)))
    assert probe_video_media(anamorphic) is None

    fractional = tmp_path / "fractional.mp4"
    fractional.write_bytes(_build_synthetic_mp4(width_frac=0x8000))
    assert probe_video_media(fractional) is None

    fragmented = tmp_path / "fragmented.mp4"
    fragmented.write_bytes(_build_synthetic_mp4(fragmented=True))
    assert probe_video_media(fragmented) is None

    corrupt = tmp_path / "corrupt.mp4"
    corrupt.write_bytes(b"not-an-mp4")
    assert probe_video_media(corrupt) is None


def test_probe_images_and_audio_headers_and_fallbacks(tmp_path: Path) -> None:
    png = tmp_path / "hold.png"
    Image.new("RGB", (320, 180), "red").save(png)
    assert probe_video_media(png) == ProbedVideoMedia("photo", 320, 180, 10_800_000_000)

    jpg = tmp_path / "still.jpg"
    im = Image.new("RGB", (120, 80), "blue")
    exif = im.getexif()
    exif[0x0112] = 6
    im.save(jpg, exif=exif)
    assert probe_video_media(jpg) == ProbedVideoMedia("photo", 120, 80, 10_800_000_000)

    webp = tmp_path / "still.webp"
    Image.new("RGB", (200, 100), "green").save(webp)
    assert probe_video_media(webp) == ProbedVideoMedia("photo", 200, 100, 10_800_000_000)

    gif = tmp_path / "anim.gif"
    Image.new("RGB", (32, 32), "yellow").save(gif)
    assert probe_video_media(gif) is None

    wav = tmp_path / "voice.wav"
    _write_wav(wav, seconds=1.234)
    assert probe_audio_media(wav) == ProbedAudioMedia(1_234_000)

    m4a = tmp_path / "bgm.m4a"
    m4a.write_bytes(_build_synthetic_mp4(include_video=False, include_audio=True, timescale=1000, duration=4200))
    assert probe_audio_media(m4a) == ProbedAudioMedia(4_200_000)

    # 含视频轨的 mp4 不可走音频快路径，须回退给 AudioMaterial 触发原校验错误。
    video_mp4 = tmp_path / "has_video.mp4"
    video_mp4.write_bytes(_build_synthetic_mp4(include_video=True, include_audio=True))
    assert probe_audio_media(video_mp4) is None

    # 最小合法 FLAC STREAMINFO：sample_rate=44100, total_samples=88200 -> 2.0s。
    flac = tmp_path / "tone.flac"
    sample_rate = 44100
    total_samples = 88200
    packed = (sample_rate << 44) | (1 << 41) | (15 << 36) | total_samples
    streaminfo = b"\x00" * 10 + packed.to_bytes(8, "big") + b"\x00" * 16
    flac.write_bytes(b"fLaC" + bytes([0x80, 0x00, 0x00, 34]) + streaminfo)
    assert probe_audio_media(flac) == ProbedAudioMedia(2_000_000)

    mp3 = tmp_path / "song.mp3"
    mp3.write_bytes(b"ID3" + b"\x00" * 32)
    assert probe_audio_media(mp3) is None


def test_unbundled_project_assets_skip_staging_hardlinks_and_still_verify(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    (project_dir / "versions" / "videos").mkdir(parents=True)
    (project_dir / "versions" / "audio").mkdir(parents=True)
    (project_dir / "materials").mkdir(parents=True)

    video_rel = "versions/videos/clip.mp4"
    audio_rel = "versions/audio/narr.wav"
    bundled_img_rel = "materials/clip.png"
    (project_dir / video_rel).write_bytes(_build_synthetic_mp4(width=640, height=360, timescale=1000, duration=2000))
    _write_wav(project_dir / audio_rel, seconds=1.5)
    Image.new("RGB", (64, 64), "red").save(project_dir / bundled_img_rel)
    hold_png = tmp_path / "hold_src.png"
    Image.new("RGB", (640, 360), "black").save(hold_png)

    placement = DraftPlacement(
        duration_us=3_000_000,
        clips=(
            PlacedClip("c1", "E1S01", video_rel, 0, 0, 1_500_000, 1.0, 500_000, media_duration_us=2_000_000),
            PlacedClip("c2", None, bundled_img_rel, 2_000_000, 0, 1_000_000, 0.0, 0, is_image=True),
        ),
        narrations=(PlacedNarration("c1", audio_rel, 0, 1_500_000),),
        subtitles=(),
    )

    workspace = tmp_path / "ws"
    workspace.mkdir()
    output = tmp_path / "draft.zip"
    write_jianying_draft(
        placement,
        project_dir=project_dir,
        width=1080,
        height=1920,
        hold_frames={"c1": hold_png},
        with_narration_track=True,
        output=output,
        workspace=workspace,
    )

    # 未打包的项目素材（versions/...）不在暂存目录创建硬链接；仅打包素材与定格帧落入 workspace/assets。
    staged_names = sorted(p.name for p in (workspace / ASSETS_DIR).iterdir())
    assert staged_names == ["clip.png", "hold_c1.png"]

    verify_jianying_draft(output, project_dir=project_dir, expected_duration_us=3_000_000)
    with zipfile.ZipFile(output) as archive:
        index = json.loads(archive.read(INDEX_NAME))
        content = json.loads(archive.read(f"{DRAFT_DIR}/{CONTENT_NAME}"))
    assert index["assets"] == {
        "clip.mp4": {"project": video_rel},
        "hold_c1.png": {"bundled": True},
        "clip.png": {"bundled": True},
        "narr.wav": {"project": audio_rel},
    }
    videos = content["materials"]["videos"]
    audios = content["materials"]["audios"]
    assert [(m["path"], m["type"], m["width"], m["height"], m["duration"]) for m in videos] == [
        (f"{ASSETS_PLACEHOLDER}/clip.mp4", "video", 640, 360, 2_000_000),
        (f"{ASSETS_PLACEHOLDER}/hold_c1.png", "photo", 640, 360, 10_800_000_000),
        (f"{ASSETS_PLACEHOLDER}/clip.png", "photo", 64, 64, 10_800_000_000),
    ]
    assert [(m["path"], m["duration"]) for m in audios] == [
        (f"{ASSETS_PLACEHOLDER}/narr.wav", 1_500_000),
    ]


def test_missing_unbundled_project_asset_still_raises(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    placement = DraftPlacement(
        duration_us=1_000_000,
        clips=(PlacedClip("c1", "E1S01", "versions/videos/missing.mp4", 0, 0, 1_000_000, 1.0, 0),),
        narrations=(),
        subtitles=(),
    )
    with pytest.raises(JianyingDraftArchiveError, match=r"missing\.mp4"):
        write_jianying_draft(
            placement,
            project_dir=tmp_path,
            width=1080,
            height=1920,
            hold_frames={},
            with_narration_track=False,
            output=tmp_path / "out.zip",
            workspace=workspace,
        )
