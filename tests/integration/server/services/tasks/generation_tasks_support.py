"""server.services.tasks.generation_tasks 测试共享的替身与 helper。"""

import asyncio
import copy
import json
from collections.abc import Callable
from pathlib import Path

from lib.artifacts.artifact_manifest import (
    ArtifactBasis,
    ArtifactKey,
    ArtifactManifest,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.version_manager import VersionManager
from lib.config.resolver import ProviderModel
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from server.services.tasks import generation_tasks
from server.services.tasks.generation_context import (
    AudioLaneResult,
    GenerationContext,
    ImageLaneResult,
    VideoLaneResult,
)
from tests.factories import make_video_request_facts
from tests.fakes import stage_and_commit


def async_return(value):
    """Create an async function that always returns the given value (ignoring args)."""

    async def _inner(*args, **kwargs):
        return value

    return _inner


def fake_resolve_ctx(
    generator,
    *,
    image_provider=("openai", "gpt-image-2"),
    image_resolution=None,
    image_max_reference_images=None,
    video_provider=("ark", "seedance"),
    video_backend_model=None,
    video_resolution="720p",
    supported_durations=(4, 6, 8),
    duration_endpoint_fixed=False,
    voice_consistency="soft",
    requested_generate_audio=True,
    video_request_facts=None,
    seen_lane_requests=None,
):
    """lane 感知的假 resolve_generation_context：按调用方声明的 lane 拼装 frozen dataclass 产物。

    video lane 声明了路线时附带视频请求事实：``video_request_facts`` 给定时原样使用（可为失败对象），
    否则按本替身的身份、分辨率与档位参数构造一份未收窄的事实。
    ``seen_lane_requests`` 传入 list 时记录每次调用声明的 lane 请求，供断言任务只声明
    自己用到的 lane。
    """

    async def _resolve(
        project_name,
        payload,
        *,
        project,
        project_path=None,
        user_id="default",
        episode=None,
        image=None,
        video=None,
        audio=None,
    ):
        if seen_lane_requests is not None:
            seen_lane_requests.append({"image": image, "video": video, "audio": audio})
        image_lane = None
        if image is not None:
            provider, model = image_provider
            image_lane = ImageLaneResult(
                provider_model=ProviderModel(provider, model),
                backend_name=provider,
                backend_model=model,
                resolution=image_resolution,
                max_reference_images=image_max_reference_images,
            )
        video_lane = None
        if video is not None:
            provider, model = video_provider
            backend_model = video_backend_model or model
            request_facts = video_request_facts
            if request_facts is None and video.route is not None:
                request_facts = make_video_request_facts(
                    route=video.route,
                    generation_type=video.generation_type or "i2v",
                    provider_id=provider,
                    model_id=backend_model,
                    resolution=video_resolution,
                    supported_durations=tuple(supported_durations),
                    allowed_durations=tuple(supported_durations),
                    duration_endpoint_fixed=duration_endpoint_fixed,
                    requested_generate_audio=requested_generate_audio,
                    has_audio_track=voice_consistency != "none",
                    audio_switch_controllable=True,
                    max_reference_images=None,
                    voice_consistency=voice_consistency,
                )
            video_lane = VideoLaneResult(
                provider_model=ProviderModel(provider, model),
                backend_name=provider,
                backend_model=backend_model,
                resolution=video_resolution,
                request_facts=request_facts,
            )
        audio_lane = None
        if audio is not None:
            audio_lane = AudioLaneResult(
                provider_model=ProviderModel("dashscope", "configured-tts"),
                backend_name="dashscope",
                backend_model="actual-tts",
                voices=(),
            )
        return GenerationContext(
            generator=generator,
            image_lane=image_lane,
            video_lane=video_lane,
            audio_lane=audio_lane,
        )

    return _resolve


class SheetGenerator:
    """按生产口径经正式图活化回调提交一张生成的资产图。"""

    def __init__(self, project_dir: Path, content: bytes) -> None:
        self.versions = VersionManager(project_dir)
        self._project_dir = project_dir
        self._content = content

    async def generate_image_async(self, *, resource_type, resource_id, commit_formal_output, **_kwargs):
        current = self._project_dir / resource_type / f"{resource_id}.png"
        staged = self._project_dir / resource_type / f".{resource_id}.staged.png"
        return current, await stage_and_commit(commit_formal_output, staged, current, self._content, {})


class FakeGenerator:
    def __init__(self, project_path: Path | None = None):
        self.project_path = project_path
        self.image_calls = []
        self.image_reference_bytes = []
        self.video_calls = []
        self.versions = self
        self.current_versions = {}

    async def generate_image_async(self, **kwargs):
        self.image_calls.append(kwargs)
        return await asyncio.to_thread(self._produce_and_commit, kwargs)

    def _produce_and_commit(self, kwargs) -> tuple[Path, int]:
        self._materialize_image(kwargs["resource_type"], kwargs["resource_id"])
        self.image_reference_bytes.append(
            [
                (reference["image"] if isinstance(reference, dict) else reference).read_bytes()
                for reference in kwargs.get("reference_images") or []
            ]
        )
        current = Path("/tmp/image.png")
        version = kwargs["commit_formal_output"](current, current, {})
        return current, version

    def commit_staged_version(self, resource_type, resource_id, prompt, *, on_commit=None, **_kwargs):
        self.current_versions[(resource_type, resource_id)] = 1
        if on_commit is not None:
            on_commit()
        return 1

    def _materialize_image(self, resource_type: str, resource_id: str) -> None:
        if self.project_path is None:
            return
        from lib.project.resource_paths import resource_relative_path

        target = self.project_path / resource_relative_path(resource_type, resource_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"png")

    async def generate_video_async(self, **kwargs):
        self.video_calls.append(kwargs)
        return Path("/tmp/video.mp4"), 2, "ref", "uri"

    def get_versions(self, resource_type, resource_id):
        return {"versions": [{"version": 1, "created_at": "2026-01-01T00:00:00Z"}]}

    def get_current_version(self, resource_type, resource_id):
        return self.current_versions.get((resource_type, resource_id), 0)

    def reject_current_version(self, resource_type, resource_id, *, rejected_version, current_file, on_reject=None):
        key = (resource_type, resource_id)
        if self.current_versions.get(key) != rejected_version:
            return False
        self.current_versions[key] = 0
        if on_reject is not None:
            on_reject()
        return True


def _default_task_project(script_file: str = "episode_1.json") -> dict:
    return {
        "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
        "generation_mode": "storyboard",
        "aspect_ratio": "9:16",
        "episodes": [{"episode": 1, "script_file": f"scripts/{script_file}"}],
        "content_mode": "narration",
        "style": "Anime",
        "style_description": "cinematic",
        "narration_delivery": "use_tts",
        "audio_backend": "dashscope/actual-tts",
        "narration_voice": "Cherry",
        "narration_speed": 1.1,
        "characters": {
            "Alice": {
                "description": "hero",
                "character_sheet": "characters/Alice.png",
                "reference_image": "characters/refs/Alice-ref.png",
            }
        },
        "scenes": {"祠堂": {"description": "temple", "scene_sheet": "scenes/祠堂.png"}},
        "props": {"玉佩": {"description": "jade", "prop_sheet": "props/玉佩.png"}},
        "products": {
            "保温杯": {
                "description": "不锈钢保温杯",
                "product_sheet": "",
                "brand": "",
                "reference_images": ["products/refs/保温杯_1.jpg"],
                "selling_points": [],
            }
        },
    }


def _default_task_script() -> dict:
    return {
        "episode": 1,
        "content_mode": "narration",
        "segments": [
            {
                "segment_id": "E1S01",
                "duration_seconds": 4,
                "segment_break": False,
                "characters_in_segment": [],
                "scenes": [],
                "props": [],
                "image_prompt": "首镜头",
            },
            {
                "segment_id": "E1S02",
                "duration_seconds": 4,
                "segment_break": False,
                "characters_in_segment": ["Alice"],
                "scenes": ["祠堂"],
                "props": ["玉佩"],
                "image_prompt": {
                    "scene": "在雨夜街道",
                    "composition": {
                        "shot_type": "Medium Shot",
                        "lighting": "暖光",
                        "ambiance": "薄雾",
                    },
                },
            },
            {
                "segment_id": "E1S03",
                "duration_seconds": 4,
                "segment_break": True,
                "characters_in_segment": ["Alice"],
                "scenes": ["祠堂"],
                "props": ["玉佩"],
                "image_prompt": "切场后的镜头",
            },
        ],
    }


def _seed_default_files(project_path: Path) -> None:
    (project_path / "storyboards").mkdir(parents=True, exist_ok=True)
    (project_path / "characters" / "refs").mkdir(parents=True, exist_ok=True)
    (project_path / "scenes").mkdir(parents=True, exist_ok=True)
    (project_path / "props").mkdir(parents=True, exist_ok=True)
    (project_path / "products" / "refs").mkdir(parents=True, exist_ok=True)
    (project_path / "storyboards" / "scene_E1S01.png").write_bytes(b"png")
    (project_path / "characters" / "Alice.png").write_bytes(b"png")
    (project_path / "characters" / "refs" / "Alice-ref.png").write_bytes(b"png")
    (project_path / "scenes" / "祠堂.png").write_bytes(b"png")
    (project_path / "props" / "玉佩.png").write_bytes(b"png")
    (project_path / "products" / "refs" / "保温杯_1.jpg").write_bytes(b"jpg")


def _script_rel_path(script_file: str) -> str:
    normalized = str(script_file).replace("\\", "/")
    return normalized if normalized.startswith("scripts/") else f"scripts/{normalized}"


def mutate_project_json(project_path: Path, mutate: Callable[[dict], None]) -> dict:
    """Read, mutate, and persist ``project.json`` on disk."""
    path = project_path / "project.json"
    project = json.loads(path.read_text(encoding="utf-8"))
    mutate(project)
    path.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    return project


def mutate_script_json(
    project_path: Path,
    mutate: Callable[[dict], None],
    script_file: str = "scripts/episode_1.json",
) -> dict:
    """Read, mutate, and persist an episode script JSON on disk."""
    path = project_path / _script_rel_path(script_file)
    script = json.loads(path.read_text(encoding="utf-8"))
    mutate(script)
    path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    return script


def register_stale_visual_claim(project_path: Path, key: ArtifactKey, artifact_path: str) -> None:
    ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).register(
        key,
        artifact_path=artifact_path,
        basis=ArtifactBasis.build("test/visual-reference", kind_version=1, inputs={}),
    )


def _register_episode_script_artifact(project_path: Path, script_file: str = "episode_1.json") -> None:
    """Register episode 1's bound script in the Manifest — the only ledger of generated artifacts."""
    ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).register(
        ArtifactKey.episode_script(1),
        artifact_path=_script_rel_path(script_file),
        basis=ArtifactBasis.build("test/episode-script", kind_version=1, inputs={}),
    )


def register_asset_sheet_claims(project_path: Path) -> None:
    """Register every asset sheet currently declared in ``project.json`` and present on disk."""
    from lib.project.asset_types import ASSET_SPECS

    project = json.loads((project_path / "project.json").read_text(encoding="utf-8"))
    for asset_type, spec in ASSET_SPECS.items():
        bucket = project.get(spec.bucket_key) or {}
        for name, entry in bucket.items():
            sheet = (entry or {}).get(spec.sheet_field)
            if isinstance(sheet, str) and sheet and (project_path / sheet).is_file():
                register_stale_visual_claim(
                    project_path,
                    ArtifactKey.asset_sheet(asset_type, name),
                    sheet,
                )


def seed_real_task_project(
    tmp_path: Path,
    project_name: str = "demo",
    *,
    project_overrides: dict | None = None,
    script: dict | None = None,
    script_file: str = "episode_1.json",
    register_script: bool = True,
    register_sheets: bool = False,
    seed_files: bool = True,
) -> tuple[ProjectManager, Path]:
    """Seed a real on-disk project backed by ``ProjectManager(tmp_path)``."""
    pm = ProjectManager(tmp_path)
    project_path = pm.projects_dir / project_name
    project_path.mkdir(parents=True, exist_ok=True)
    if seed_files:
        _seed_default_files(project_path)

    project = _default_task_project(script_file)
    if project_overrides:
        project.update(copy.deepcopy(project_overrides))
    (project_path / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")

    script_data = copy.deepcopy(script) if script is not None else _default_task_script()
    script_path = project_path / _script_rel_path(script_file)
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(json.dumps(script_data, ensure_ascii=False), encoding="utf-8")

    if register_script:
        _register_episode_script_artifact(project_path, script_file)
    if register_sheets:
        register_asset_sheet_claims(project_path)
    return pm, project_path


def seed_current_storyboard(
    project_path: Path,
    resource_id: str = "E1S01",
    *,
    script_file: str = "episode_1.json",
    artifact_path: str | None = None,
) -> None:
    """Record one already-generated storyboard in the script JSON and Manifest."""
    resolved_path = artifact_path or f"storyboards/scene_{resource_id}.png"

    def _set_pointer(script: dict) -> None:
        items, id_field, _kind = generation_tasks.resolve_items(script)
        item = next(candidate for candidate in items if str(candidate.get(id_field)) == resource_id)
        item.setdefault("generated_assets", {})["storyboard_image"] = resolved_path

    mutate_script_json(project_path, _set_pointer, script_file)
    register_stale_visual_claim(
        project_path,
        ArtifactKey.episode_storyboard(1, resource_id),
        resolved_path,
    )


_EIGHT_REFERENCE_CHARACTERS = ["配角1", "配角2", "配角3", "配角4", "配角5"]


def seed_eight_reference_project(tmp_path: Path, project_name: str = "demo") -> tuple[ProjectManager, Path]:
    """E1S02 装配出 8 张参考图：6 张角色 sheet + 1 张场景 + 1 张道具（无上一分镜图），正文指认首角色、道具与场景。"""
    pm, project_path = seed_real_task_project(tmp_path, project_name)

    def _add_chars(project: dict) -> None:
        for name in _EIGHT_REFERENCE_CHARACTERS:
            project["characters"][name] = {"description": name, "character_sheet": f"characters/{name}.png"}
            (project_path / "characters" / f"{name}.png").write_bytes(b"png")

    def _update_segment(script: dict) -> None:
        segment = script["segments"][1]
        segment["characters_in_segment"] = ["Alice", *_EIGHT_REFERENCE_CHARACTERS]
        segment["image_prompt"] = {
            "scene": "@[Alice]握着@[玉佩]立在@[祠堂]门口",
            "composition": {"shot_type": "Medium Shot", "lighting": "暖光", "ambiance": "薄雾"},
        }

    mutate_project_json(project_path, _add_chars)
    mutate_script_json(project_path, _update_segment)
    register_asset_sheet_claims(project_path)
    return pm, project_path


def seed_ad_task_project(
    tmp_path: Path,
    *,
    with_sheet: bool,
    project_name: str = "demo",
) -> tuple[ProjectManager, Path]:
    """ad 项目 fixture：商品分镜 E1S02（引用保温杯）+ 氛围分镜 E1S01。"""
    ad_script = {
        "episode": 1,
        "content_mode": "ad",
        "shots": [
            {
                "shot_id": "E1S01",
                "section": "hook",
                "duration_seconds": 4,
                "voiceover_text": "开场",
                "characters_in_shot": ["Alice"],
                "scenes": ["祠堂"],
                "props": [],
                "products_in_shot": [],
                "image_prompt": "氛围开场",
            },
            {
                "shot_id": "E1S02",
                "section": "product_reveal",
                "duration_seconds": 4,
                "voiceover_text": "商品亮相",
                "characters_in_shot": ["Alice"],
                "scenes": ["祠堂"],
                "props": [],
                "products_in_shot": ["保温杯"],
                "image_prompt": "商品特写",
            },
        ],
    }
    pm, project_path = seed_real_task_project(
        tmp_path,
        project_name,
        project_overrides={"content_mode": "ad"},
        script=ad_script,
    )
    if with_sheet:
        (project_path / "products" / "保温杯.png").write_bytes(b"png")
        mutate_project_json(
            project_path, lambda p: p["products"]["保温杯"].__setitem__("product_sheet", "products/保温杯.png")
        )
    register_asset_sheet_claims(project_path)
    return pm, project_path


def skip_artifact_registration(monkeypatch) -> None:
    """正式图提交跳过产物清单登记（视作登记成功），用例只看提交与项目写回。"""
    monkeypatch.setattr(
        "server.services.tasks.formal_image_commit.register_current_resource_artifact", lambda *_a, **_kw: True
    )
