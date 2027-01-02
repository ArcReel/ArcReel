"""Test data factories — reduce boilerplate when constructing common objects."""

import functools
import math
import os
import struct
import subprocess
import tempfile
import wave
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lib.db.repositories.display_names import build_display_names
from lib.i18n.display_names import DisplayNames
from lib.infra.ffmpeg import ffmpeg_executable
from server.agent_runtime.models import SessionMeta

if TYPE_CHECKING:
    from arcreel_market_core.video_backend_contract import VideoGenerationRequest
    from lib.artifacts.video_artifact_facts import VideoArtifactCurrencyFacts
    from lib.backends.image_backends.base import ReferenceImage


def make_translator(locale: str = "zh") -> Callable[..., str]:
    """Create a translator function bound to a fixed locale for testing."""
    from lib.i18n import _ as i18n_translate

    def translate(key: str, **kwargs) -> str:
        return i18n_translate(key, locale=locale, **kwargs)

    return translate


def make_display_names(
    locale: str = "zh",
    *,
    providers: Mapping[str, str] | None = None,
    models: Mapping[tuple[str, str], str] | None = None,
) -> DisplayNames:
    """内置注册表名称加上给定的自定义供应商与模型名称组成的显示名目录，不经数据库。"""
    return build_display_names(locale, custom_providers=providers or {}, custom_models=models or {})


def image_bytes(shade: int = 0, *, fmt: str = "PNG") -> bytes:
    """A decodable image; shades distinguish ordered references in requests."""
    return solid_image_bytes(fmt, (shade % 256, 0, 0), size=(2, 2))


def solid_image_bytes(fmt: str, color: tuple[int, int, int], size: tuple[int, int] = (8, 8)) -> bytes:
    from PIL import Image

    output = BytesIO()
    Image.new("RGB", size, color).save(output, format=fmt)
    return output.getvalue()


def wav_bytes(duration_seconds: float, sample_rate: int = 8000, *, tone_hz: float | None = None) -> bytes:
    """纯 stdlib 生成 wav 字节（不依赖 ffmpeg）：默认静音；给出 ``tone_hz`` 时是该频率的正弦音，供需要听得见的用例使用。"""
    frames = int(duration_seconds * sample_rate)
    if tone_hz is None:
        samples = b"\x00\x00" * frames
    else:
        samples = b"".join(
            struct.pack("<h", round(12000 * math.sin(2 * math.pi * tone_hz * index / sample_rate)))
            for index in range(frames)
        )
    buf = BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples)
    return buf.getvalue()


def run_bundled_ffmpeg(*args: str) -> None:
    """用随包 ffmpeg 现场合成测试素材；失败即抛 CalledProcessError。"""
    subprocess.run(
        [ffmpeg_executable(), "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *args],
        capture_output=True,
        check=True,
    )


@functools.lru_cache(maxsize=32)
def _encoded_sample(suffix: str, *args: str) -> bytes:
    """同一 worker 的相同合成参数只编码一次；用例只拿字节，不共享可改写的文件。"""
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / f"sample{suffix}"
        run_bundled_ffmpeg(*args, str(output))
        return output.read_bytes()


def make_test_video(path: Path, *, duration_sec: float = 1.0, fps: int = 30) -> None:
    """使用随包 ffmpeg 生成极短测试视频（64x64 像素）"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        _encoded_sample(
            path.suffix,
            "-f",
            "lavfi",
            "-i",
            f"color=black:size=64x64:duration={duration_sec}:rate={fps}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
        )
    )


def make_test_clip(path: Path, *, size: str, fps: int, seconds: float, tone: bool) -> None:
    """用随包 ffmpeg 现场合成一段低分辨率测试画面（``testsrc``），``tone`` 时带一条等长正弦音轨。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    audio = ("-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:a", "aac") if tone else ()
    path.write_bytes(
        _encoded_sample(
            path.suffix,
            "-f",
            "lavfi",
            "-i",
            f"testsrc=size={size}:rate={fps}:duration={seconds}",
            *audio,
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-shortest",
        )
    )


def make_signal_clip(path: Path) -> None:
    """用随包 ffmpeg 合成 25 fps、320x180、共 5 秒的带信号素材。

    0–1 s 运动画面，1–2 s 纯黑，2–3 s 另一段运动画面，3–5 s 定格；镜头切换点在 1、2、3 s。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    run_bundled_ffmpeg(
        "-filter_complex",
        "testsrc=size=320x180:rate=25:duration=1[moving];"
        "color=black:size=320x180:rate=25:duration=1[black];"
        "testsrc2=size=320x180:rate=25:duration=1[other];"
        "testsrc=size=320x180:rate=25:duration=0.04,loop=loop=49:size=1,setpts=N/25/TB[still];"
        "[moving][black][other][still]concat=n=4:v=1:a=0[v]",
        "-map",
        "[v]",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(path),
    )


def install_current_video(project_path: Path, resource_type: str, unit_id: str, source: Path) -> int:
    """把 ``source`` 登记为视频单元的新 current 版本并放到正式路径上；返回版本号。"""
    import shutil

    from lib.artifacts.version_manager import VersionManager
    from lib.project.resource_paths import resource_relative_path

    version = VersionManager(project_path).add_version(resource_type, unit_id, "prompt", source_file=source)
    target = project_path / resource_relative_path(resource_type, unit_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return version


def install_uploaded_video(
    project_path: Path, resource_type: str, unit_id: str, *, seconds: float, episode: int = 1
) -> None:
    """把一段现场合成的测试画面（带音轨）作为视频单元的手动上传版本，放到正式路径并登记脚本指针与产物清单。"""
    import json

    from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactManifest, ProjectArtifactManifestAdapter
    from lib.artifacts.version_manager import MANUAL_UPLOAD_VERSION_SOURCE, VersionManager
    from lib.artifacts.visual_artifact_provenance import build_uploaded_video_basis
    from lib.infra.content_digest import sha256_file
    from lib.project.resource_paths import resource_relative_path
    from lib.script.script_editor import resolve_items

    staged = project_path / f".{unit_id}.upload.mp4"
    make_test_clip(staged, size="160x90", fps=30, seconds=seconds, tone=True)
    relative_path = resource_relative_path(resource_type, unit_id)
    current_file = project_path / relative_path
    VersionManager(project_path).commit_staged_version(
        resource_type,
        unit_id,
        "",
        staged_file=staged,
        current_file=current_file,
        source=MANUAL_UPLOAD_VERSION_SOURCE,
    )
    script_path = project_path / "scripts" / f"episode_{episode}.json"
    if script_path.is_file():
        script = json.loads(script_path.read_text(encoding="utf-8"))
        items, id_field, _kind = resolve_items(script)
        for item in items:
            if isinstance(item, dict) and str(item.get(id_field)) == unit_id:
                assets = item.setdefault("generated_assets", {})
                if isinstance(assets, dict):
                    assets["video_clip"] = relative_path
                script_path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
                break
    ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).register(
        ArtifactKey.episode_video(episode, unit_id),
        artifact_path=relative_path,
        basis=build_uploaded_video_basis(content_digest=sha256_file(current_file)),
    )


def make_test_video_with_audio_tail(
    path: Path,
    *,
    video_duration_sec: float = 1.0,
    audio_duration_sec: float = 1.5,
    fps: int = 30,
) -> None:
    """生成音轨/容器尾部比视频轨更长的极短 MP4。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    run_bundled_ffmpeg(
        "-f",
        "lavfi",
        "-i",
        f"color=black:size=64x64:duration={video_duration_sec}:rate={fps}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:duration={audio_duration_sec}",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        str(path),
    )


def make_session_meta(**overrides) -> SessionMeta:
    """Build a SessionMeta with sensible defaults.

    Any keyword argument overrides the corresponding default field.
    """
    defaults = {
        "id": "session-1",
        "project_name": "demo",
        "title": "demo",
        "status": "running",
        "created_at": datetime(2026, 2, 9, 8, 0, 0, tzinfo=UTC),
        "updated_at": datetime(2026, 2, 9, 8, 0, 0, tzinfo=UTC),
    }
    defaults.update(overrides)
    return SessionMeta(**defaults)


def custom_endpoint_definition(**overrides: Any) -> dict[str, Any]:
    """最小可用的声明式调用端点定义：单张首帧、提交 + 轮询、扁平取值，校验零错误零警告。

    用例就地改出反例或补上可选构造；``overrides`` 覆盖顶层键（如换 ``meta`` 造重复血统）。
    """
    definition: dict[str, Any] = {
        "kind": "declarative",
        "schema_version": "1.2.0",
        "meta": {"name": "示例端点", "author": "ArcReel", "version": "0.1.0"},
        "auth": {"headers": {"Authorization": "Bearer {{ api_key }}"}},
        "inputs": {"first_frame": {"source": "start_image", "encoding": "data_uri"}},
        "enum_maps": {"duration": {"5": 5, "10": 10}},
        "submit": {
            "method": "POST",
            "url": "{{ base_url }}/v1/video/create",
            "body": {
                "model": "{{ model }}",
                "prompt": "{{ prompt }}",
                "image": "{{ inputs.first_frame }}",
                "duration": "{{ duration }}",
            },
            "extract": {"task_id": ["$.task_id"], "error": ["$.error.message"]},
        },
        "poll": {
            "method": "GET",
            "url": "{{ base_url }}/v1/video/fetch/{{ task_id }}",
            "extract": {"status": ["$.status"], "video_url": ["$.video_url"], "error": ["$.error"]},
        },
        "status_map": {"pending": "queued", "processing": "running", "completed": "succeeded", "failed": "failed"},
        "capabilities": {"first_frame": True},
    }
    definition.update(overrides)
    return definition


def image_endpoint_definition(**overrides: Any) -> dict[str, Any]:
    """最小可用的声明式图片定义：文生图、提交 + 轮询、取图片 URL，校验零错误零警告。

    协议形状取「OpenAI 风格路径 + 异步任务」一类供应商：提交返回 ``data[0].task_id``，轮询读
    ``data.status``，取图 ``data.result.images[0].url[0]``。用例就地改出反例。
    """
    definition: dict[str, Any] = {
        "kind": "declarative",
        "schema_version": "1.2.0",
        "media_type": "image",
        "meta": {"name": "示例图片端点", "author": "ArcReel", "version": "0.1.0"},
        "auth": {"headers": {"Authorization": "Bearer {{ api_key }}"}},
        "submit": {
            "method": "POST",
            "url": "{{ base_url }}/v1/images/generations",
            "body": {
                "model": "{{ model }}",
                "prompt": "{{ prompt }}",
                "size": "{{ width }}x{{ height }}",
                "seed": "{{ seed }}",
            },
            "extract": {"task_id": ["$.data[0].task_id"], "error": ["$.error.message"]},
        },
        "poll": {
            "method": "GET",
            "url": "{{ base_url }}/v1/tasks/{{ task_id }}",
            "extract": {
                "status": ["$.data.status"],
                "image_url": ["$.data.result.images[0].url[0]"],
                "error": ["$.data.error.message"],
            },
        },
        "status_map": {
            "pending": "queued",
            "processing": "running",
            "completed": "succeeded",
            "failed": "failed",
            "cancelled": "failed",
        },
        "capabilities": {"text_to_image": True},
    }
    definition.update(overrides)
    return definition


def comfyui_api_workflow() -> dict[str, Any]:
    """最小可用的 ComfyUI「Export (API)」导出物：文生视频一条链路，节点 id 与真实导出同为数字串。

    每类字段各有一例：字面值（``6.text``）、连线（``6.clip``）、可绑的数值（``5.width``、``3.seed``）、
    产物节点（``9``）。用例就地改出反例。
    """
    return {
        "3": {
            "class_type": "KSampler",
            "inputs": {
                "seed": 123456,
                "steps": 20,
                "model": ["4", 0],
                "positive": ["6", 0],
                "negative": ["7", 0],
                "latent_image": ["5", 0],
            },
            "_meta": {"title": "KSampler"},
        },
        "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "wan_2_2.safetensors"}},
        "5": {"class_type": "EmptyLatentImage", "inputs": {"width": 832, "height": 480, "batch_size": 1}},
        "6": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": "一只猫", "clip": ["4", 1]},
            "_meta": {"title": "正向"},
        },
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "", "clip": ["4", 1]}, "_meta": {"title": "负向"}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
        "9": {"class_type": "SaveVideo", "inputs": {"images": ["8", 0], "fps": 16}, "_meta": {"title": "存视频"}},
    }


def comfyui_endpoint_definition(**overrides: Any) -> dict[str, Any]:
    """最小可用的 ComfyUI 端点定义：绑定齐备、校验零错误。

    ``overrides`` 覆盖顶层键；改 ``bindings`` 或 ``media_type`` 即可造出各类反例。
    ``media_type="image"`` 且未自带 ``bindings`` 时不含 ``fps`` 绑定：图像端点没有帧率这一维。
    """
    definition: dict[str, Any] = {
        "kind": "comfyui",
        "schema_version": "1.0.0",
        "meta": {"name": "示例 ComfyUI 端点", "author": "ArcReel", "version": "0.1.0"},
        "media_type": "video",
        "workflow": comfyui_api_workflow(),
        "bindings": {
            "prompt": [{"node": "6", "input": "text", "class_type": "CLIPTextEncode", "title": "正向"}],
            "negative_prompt": [{"node": "7", "input": "text", "class_type": "CLIPTextEncode", "title": "负向"}],
            "width": [{"node": "5", "input": "width", "class_type": "EmptyLatentImage", "step": 16}],
            "height": [{"node": "5", "input": "height", "class_type": "EmptyLatentImage", "step": 16}],
            "seed": [{"node": "3", "input": "seed", "class_type": "KSampler", "policy": "random"}],
            "fps": [{"node": "9", "input": "fps", "class_type": "SaveVideo", "direction": "read"}],
            "output": [{"node": "9", "class_type": "SaveVideo", "title": "存视频"}],
        },
    }
    definition.update(overrides)
    if definition["media_type"] == "image" and "bindings" not in overrides:
        del definition["bindings"]["fps"]
    return definition


def comfyui_storyboard_voice_definition() -> dict[str, Any]:
    from lib.custom_provider.comfyui.inference import infer_bindings

    definition = comfyui_endpoint_definition(
        workflow={
            "10": {"class_type": "LoadImage", "inputs": {"image": "frame.png"}},
            "11": {"class_type": "LoadAudio", "inputs": {"audio": "voice.wav"}},
            "12": {
                "class_type": "TalkingVideo",
                "inputs": {"start_image": ["10", 0], "reference_audio": ["11", 0], "prompt": "p"},
            },
            "13": {"class_type": "CreateVideo", "inputs": {"images": ["12", 0], "audio": ["12", 1], "fps": 24}},
            "14": {"class_type": "SaveVideo", "inputs": {"video": ["13", 0]}},
        },
        bindings={
            "prompt": [{"node": "12", "class_type": "TalkingVideo", "input": "prompt"}],
            "output": [{"node": "14", "class_type": "SaveVideo"}],
        },
    )
    inferred = infer_bindings(definition)
    for key in ("start_image", "reference_audio"):
        definition["bindings"][key] = list(inferred.keys[key].selected_targets)
    return definition


def make_video_request_facts(**overrides: Any):
    """分镜路线、Veo 3.1、未设分辨率的视频请求事实；消费方测试按需覆盖字段，不手搭能力 dict。"""
    from lib.generation.video_request_facts import VideoRequestFacts

    fields: dict[str, Any] = {
        "route": "storyboard",
        "generation_type": "i2v",
        "provider_id": "gemini-aistudio",
        "model_id": "veo-3.1-generate-preview",
        "resolution": None,
        "supported_durations": (4, 6, 8),
        "allowed_durations": (4, 6, 8),
        "excluded_durations": (),
        "duration_endpoint_fixed": False,
        "requested_generate_audio": True,
        "generate_audio": True,
        "has_audio_track": True,
        "audio_switch_controllable": False,
        "max_reference_images": 3,
        "text_to_video": True,
        "first_frame": True,
        "voice_consistency": "soft",
        "max_reference_audio_count": 0,
        "reference_audio_per_image": False,
    }
    fields.update(overrides)
    return VideoRequestFacts(**fields)


def read_version_history(project_dir: Path) -> dict[str, Any]:
    """Read a project's version history snapshot via VersionManager."""
    import json

    from lib.artifacts.version_manager import VersionManager

    vm = VersionManager(project_dir)
    if vm.sqlite.path.is_file():
        return vm.sqlite.snapshot()
    if not vm.versions_file.exists():
        return {rt: {} for rt in vm.RESOURCE_TYPES}
    return json.loads(vm.versions_file.read_text(encoding="utf-8"))


def export_exchange_history(project_dir: Path) -> None:
    """Export project SQLite history to logical ``versions/versions.json`` and drop the SQLite file."""
    from lib.artifacts.version_manager import VersionManager

    manager = VersionManager(project_dir)
    if manager.sqlite.is_enabled():
        if not manager.versions_file.exists():
            manager.sqlite.export_json(manager.versions_file)
        manager.sqlite.path.unlink()


def activate_project_manifest(project_dir: Path) -> None:
    """Ensure a current-schema test project has SQLite history and an activated artifact manifest."""
    import json

    from lib.artifacts.artifact_activation import activate_artifact_target_state
    from lib.artifacts.sqlite_history import SQLiteHistory
    from lib.artifacts.version_manager import VersionManager
    from lib.project.history_activation import activate_current_history
    from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION

    project_file = project_dir / "project.json"
    if project_file.is_file():
        project = json.loads(project_file.read_text(encoding="utf-8"))
        if project.get("schema_version") != CURRENT_PROJECT_SCHEMA_VERSION:
            project["schema_version"] = CURRENT_PROJECT_SCHEMA_VERSION
            project_file.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")

    history = SQLiteHistory(project_dir)
    if not history.is_enabled():
        if VersionManager(project_dir).versions_file.exists():
            activate_current_history(project_dir)
        else:
            history.create({})
    activate_artifact_target_state(project_dir, bump_schema=False)


def activate_reference_project(project_dir: Path, project: dict[str, Any]) -> dict[str, Any]:
    """把当前 schema（v22）的参考生视频项目写盘并激活产物清单，返回项目字典。

    已登记路径、带 ``description`` 且文件在盘上的资产图由补录认领进产物清单；此后再登记的
    资产图即使文件在盘上，清单也不认领它。``project`` 的键覆盖缺省骨架；``scripts/episode_1.json`` 不存在时写一份空单元剧本。
    """
    import json

    from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION

    payload: dict[str, Any] = {
        "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
        "title": "T",
        "content_mode": "narration",
        "generation_mode": "reference_video",
        "characters": {},
        "scenes": {},
        "props": {},
        "episodes": [{"episode": 1, "title": "E1", "script_file": "scripts/episode_1.json"}],
        **project,
    }
    (project_dir / "scripts").mkdir(parents=True, exist_ok=True)
    (project_dir / "project.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    script_file = project_dir / "scripts" / "episode_1.json"
    if not script_file.exists():
        script_file.write_text(
            json.dumps({"episode": 1, "generation_mode": "reference_video", "video_units": []}, ensure_ascii=False),
            encoding="utf-8",
        )
    activate_project_manifest(project_dir)
    return json.loads((project_dir / "project.json").read_text(encoding="utf-8"))


def add_typed_video_version(
    project_path: Path,
    resource_type: str,
    resource_id: str,
    *,
    content: bytes = b"typed-video",
) -> int:
    """给一个视频单元追加一个带完整取证描述的版本（可还原），当前文件内容即 ``content``；返回版本号。"""
    from lib.artifacts.artifact_manifest import ArtifactBasis, compose_video_artifact_basis
    from lib.artifacts.version_manager import VersionManager
    from lib.artifacts.video_artifact_facts import VideoArtifactCurrencyFacts
    from lib.project.resource_paths import resource_relative_path
    from lib.speech.speech_artifact_provenance import build_video_duration_basis

    reference = resource_type == "reference_videos"
    current_file = project_path / resource_relative_path(resource_type, resource_id)
    current_file.parent.mkdir(parents=True, exist_ok=True)
    current_file.write_bytes(content)
    visual = ArtifactBasis.build(
        "artifact-visual/video-reference" if reference else "artifact-visual/video-storyboard",
        kind_version=1,
        inputs=(
            {
                "unit_id": resource_id,
                "visual_lines": ["Run."],
                "style": "cinematic",
                "canvas": {"aspect_ratio": "9:16"},
                "request_references": [],
            }
            if reference
            else {
                "resource_id": resource_id,
                "visual_prompt": "Run.",
                "canvas": {"aspect_ratio": "9:16"},
                "frames": [{"role": "storyboard", "sha256": "a" * 64}],
            }
        ),
    )
    speech = ArtifactBasis.build("artifact-speech/video", kind_version=1, inputs={"mode": "narrator_voiceover"})
    duration = build_video_duration_basis(4)
    currency = VideoArtifactCurrencyFacts(
        episode=1,
        request_duration_seconds=4,
        visual_basis=visual,
        speech_basis=speech,
        duration_basis=duration,
        video_basis=compose_video_artifact_basis(visual=visual, speech=speech, duration=duration),
        voice_style_speakers=(),
        duration_tiers=(4,),
        reference_image_limit=1 if reference else None,
        parent_version=0,
    )
    return VersionManager(project_path).add_version(
        resource_type,
        resource_id,
        "typed video",
        source_file=current_file,
        execution_checkpoint_schema_version=3,
        execution_duration_seconds=4,
        execution_request_digest="d" * 64,
        artifact_video_currency=currency.to_dict(),
        execution_script_file="episode_1.json",
    )


def register_project_sources(
    projects: Any,
    project_name: str,
    *,
    whole_source: dict[str, str] | None = None,
    own_episodes: tuple[str, ...] = (),
) -> list[int]:
    """经登记命令放入源文：``whole_source`` 是文件名到全文的整本源文，``own_episodes`` 逐集登记为自带原文的集。

    返回自带原文的集分配到的集 ID。
    """
    from lib.episode.episode_source_commands import add_own_source_episode, register_whole_source_file

    project_dir = projects.get_project_path(project_name)
    episode_ids: list[int] = []
    with projects.locked_source_registration(project_name) as (source_dir, project, undo):
        for filename, text in (whole_source or {}).items():
            (source_dir / filename).write_text(text, encoding="utf-8")
            register_whole_source_file(project, f"source/{filename}")
        episode_ids.extend(add_own_source_episode(project_dir, project, text, undo=undo) for text in own_episodes)
    return episode_ids


def make_executable(path: Path, content: str = "#!/bin/sh\necho 1.0.0\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o755)
    return path


def make_reference_images(tmp_path: Path, count: int, *, start: int = 0) -> list[ReferenceImage]:
    from lib.backends.image_backends.base import ReferenceImage

    refs = []
    for offset in range(count):
        index = start + offset
        path = tmp_path / f"ref-{index}.png"
        path.write_bytes(image_bytes(index))
        refs.append(ReferenceImage(path=str(path)))
    return refs


def make_video_request(tmp_path: Path, **overrides: Any) -> VideoGenerationRequest:
    from arcreel_market_core.video_backend_contract import VideoGenerationRequest

    values: dict[str, Any] = {
        "prompt": "a cat walking",
        "output_path": tmp_path / "out.mp4",
        "duration_seconds": 5,
        "aspect_ratio": "9:16",
    }
    values.update(overrides)
    return VideoGenerationRequest(**values)


def make_video_artifact_currency_facts(
    label: str,
    *,
    episode: int = 1,
    request_duration: int = 8,
    duration_tiers: tuple[int, ...] = (4, 8),
    parent_version: int = 0,
) -> VideoArtifactCurrencyFacts:
    from lib.artifacts.artifact_manifest import ArtifactBasis, compose_video_artifact_basis
    from lib.artifacts.video_artifact_facts import VideoArtifactCurrencyFacts
    from lib.speech.speech_artifact_provenance import build_video_duration_basis

    visual = ArtifactBasis.build(
        "artifact-visual/video-storyboard",
        kind_version=1,
        inputs={
            "resource_id": label,
            "visual_prompt": label,
            "canvas": {"aspect_ratio": "9:16"},
            "frames": [{"role": "storyboard", "sha256": "a" * 64}],
        },
    )
    speech = ArtifactBasis.build("artifact-speech/video", kind_version=1, inputs={"mode": "silent"})
    duration = build_video_duration_basis(request_duration)
    return VideoArtifactCurrencyFacts(
        episode=episode,
        request_duration_seconds=request_duration,
        visual_basis=visual,
        speech_basis=speech,
        duration_basis=duration,
        video_basis=compose_video_artifact_basis(visual=visual, speech=speech, duration=duration),
        voice_style_speakers=(),
        duration_tiers=duration_tiers,
        reference_image_limit=None,
        parent_version=parent_version,
    )


def snapshot_tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() or path.is_symlink()
    }
