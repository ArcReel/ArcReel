"""登记依据与期望依据同源：执行器经 ``freeze()`` 得到的依据等于目标态规划器经 ``expected_basis()`` 投影的依据。

同一份项目覆盖衍生引用、商品（资产图 + 原图）；激活模式下规划器看得到本轮已规划的
资产图。生成输入有缺口的目标照常登记，缺口记在依据里，生成仍被拒（ADR 0025）。
"""

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from lib.artifacts.artifact_activation import (
    ArtifactCurrencyResolver,
    activate_artifact_target_state,
    plan_artifact_target_state,
    resolve_current_artifact_basis,
)
from lib.artifacts.artifact_manifest import ArtifactBasis, ArtifactInputClaim, ArtifactKey
from lib.artifacts.generation_input import (
    StoryboardImageInput,
    asset_sheet_input,
    derivative_sheet_input,
    project_input_observation,
    storyboard_image_input,
)
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.script.script_batch_edit import ScriptBatchEditCommand, ScriptBatchEditor, script_revision

TARGET_KEY = ArtifactKey.episode_storyboard(1, "E1S02")

_IMAGES = (
    "characters/张三.png",
    "characters/derivatives/张三/劲装.png",
    "scenes/祠堂.png",
    "products/保温杯.png",
    "products/refs/保温杯_1.jpg",
    "storyboards/scene_E1S01.png",
    "characters/refs/张三.png",
    "props/玉佩.png",
    "products/refs/保温杯_2.jpg",
)


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _write_image(path: Path, shade: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (2, 2), (shade * 30 % 256, 90, 160)).save(path, format="PNG")


def _shot(shot_id: str, **fields: Any) -> dict[str, Any]:
    return {
        "shot_id": shot_id,
        "section": "hook",
        "duration_seconds": 4,
        "voiceover_text": "旁白",
        "image_prompt": "@[保温杯]在@[祠堂]里，@[张三/劲装]端详",
        "video_prompt": "端详",
        "characters_in_shot": [],
        "scenes": [],
        "props": [],
        "products_in_shot": [],
        **fields,
    }


def _project_dir(tmp_path: Path, *, target_generated: bool = False) -> Path:
    project_dir = tmp_path / "demo"
    for index, relative in enumerate(_IMAGES):
        _write_image(project_dir / relative, index)
    _write_json(
        project_dir / "project.json",
        {
            "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
            "title": "demo",
            "content_mode": "ad",
            "generation_mode": "storyboard",
            "aspect_ratio": "9:16",
            "style": "Anime",
            "style_description": "cinematic",
            "episodes": [{"episode": 1, "script_file": "scripts/episode_1.json"}],
            "characters": {
                "张三": {
                    "description": "主角",
                    "reference_image": "characters/refs/张三.png",
                    "character_sheet": "characters/张三.png",
                    "derivatives": {
                        "劲装": {"description": "换上劲装", "character_sheet": "characters/derivatives/张三/劲装.png"}
                    },
                }
            },
            "scenes": {"祠堂": {"description": "古旧祠堂", "scene_sheet": "scenes/祠堂.png"}},
            "props": {"玉佩": {"description": "青玉佩", "prop_sheet": "props/玉佩.png"}},
            "products": {
                "保温杯": {
                    "description": "不锈钢保温杯",
                    "product_sheet": "products/保温杯.png",
                    "reference_images": ["products/refs/保温杯_1.jpg", "products/refs/保温杯_2.jpg"],
                }
            },
        },
    )
    target = _shot(
        "E1S02",
        characters_in_shot=["张三/劲装"],
        scenes=["祠堂"],
        products_in_shot=["保温杯"],
    )
    if target_generated:
        _write_image(project_dir / "storyboards" / "scene_E1S02.png", 9)
        target["generated_assets"] = {"storyboard_image": "storyboards/scene_E1S02.png"}
    _write_json(
        project_dir / "scripts" / "episode_1.json",
        {
            "episode": 1,
            "content_mode": "ad",
            "shots": [
                _shot("E1S01", generated_assets={"storyboard_image": "storyboards/scene_E1S01.png"}),
                target,
            ],
        },
    )
    return project_dir


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _unbound(claims: Sequence[ArtifactInputClaim], _digests: Mapping[str, str]) -> Sequence[ArtifactInputClaim]:
    return claims


def _executor_input(project_dir: Path) -> StoryboardImageInput:
    return storyboard_image_input(
        _read_json(project_dir / "project.json"),
        _read_json(project_dir / "scripts" / "episode_1.json"),
        resource_id="E1S02",
        observation=project_input_observation(project_dir),
    )


def _registration_basis(project_dir: Path) -> ArtifactBasis:
    generation_input = _executor_input(project_dir)
    assert not generation_input.gaps, generation_input
    assert [(ref.visual.role, ref.visual.logical_id) for ref in generation_input.references] == [
        ("asset_sheet", "保温杯"),
        ("source", "保温杯"),
        ("source", "保温杯"),
        ("asset_sheet", "张三/劲装"),
        ("asset_sheet", "祠堂"),
    ]
    with generation_input.freeze(max_reference_images=6, model="m", bind_claims=_unbound) as frozen:
        return frozen.basis


def test_executor_registration_basis_equals_the_planner_expected_basis(tmp_path: Path) -> None:
    """提交后模式：规划器按磁盘清单判定资产图可用。"""

    project_dir = _project_dir(tmp_path, target_generated=True)
    activate_artifact_target_state(project_dir, bump_schema=False)

    expected = resolve_current_artifact_basis(project_dir, TARGET_KEY)

    assert expected is not None
    assert _registration_basis(project_dir) == expected


def _absent(basis: ArtifactBasis | None) -> list[object]:
    assert basis is not None
    inputs = basis.to_evidence_dict()["inputs"]
    assert isinstance(inputs, dict)
    return inputs.get("absent", [])


def test_activation_registers_a_storyboard_with_a_pending_prompt_and_an_unregistered_reference(
    tmp_path: Path,
) -> None:
    project_dir = _project_dir(tmp_path, target_generated=True)
    script_path = project_dir / "scripts" / "episode_1.json"
    script = _read_json(script_path)
    script["shots"][1]["image_prompt"] = None
    script["shots"][1]["characters_in_shot"] = ["未登记角色"]
    _write_json(script_path, script)

    plan = plan_artifact_target_state(project_dir)
    activate_artifact_target_state(project_dir, bump_schema=False, plan=plan)

    assert TARGET_KEY in plan.entries
    assert _absent(resolve_current_artifact_basis(project_dir, TARGET_KEY)) == [
        {"code": "script_prompt_pending", "id": "E1S02"},
        {"code": "reference_asset_unregistered", "type": "character", "id": "未登记角色"},
    ]
    refusal = _executor_input_refusal(project_dir)
    assert refusal == ("script_prompt_pending", "reference_asset_unregistered")


def _executor_input_refusal(project_dir: Path) -> tuple[str, ...]:
    refusal = _executor_input(project_dir).refusal
    assert refusal is not None
    return refusal.codes


@pytest.mark.parametrize(
    "invalid_fields",
    [
        pytest.param({"products_in_shot": "保温杯"}, id="malformed-reference-field"),
        pytest.param({"image_prompt": 42}, id="malformed-image-prompt"),
    ],
)
def test_activation_reports_a_storyboard_with_invalid_generation_input(tmp_path: Path, invalid_fields) -> None:
    project_dir = _project_dir(tmp_path, target_generated=True)
    script_path = project_dir / "scripts" / "episode_1.json"
    script = _read_json(script_path)
    script["shots"][1].update(invalid_fields)
    _write_json(script_path, script)

    plan = plan_artifact_target_state(project_dir)

    assert TARGET_KEY not in plan.entries
    [skipped] = [item for item in plan.skipped if item.resource_id == "E1S02"]
    assert skipped.artifact_path == "storyboards/scene_E1S02.png"
    assert next(iter(invalid_fields)) in skipped.reason


_SHEET_TARGETS = [
    pytest.param(ArtifactKey.asset_sheet("character", "张三"), 1, id="character-with-original"),
    pytest.param(ArtifactKey.asset_sheet("scene", "祠堂"), 0, id="scene"),
    pytest.param(ArtifactKey.asset_sheet("prop", "玉佩"), 0, id="prop"),
    pytest.param(ArtifactKey.asset_sheet("product", "保温杯"), 2, id="product-with-originals"),
    pytest.param(ArtifactKey.asset_sheet("character", "张三/劲装"), 1, id="derivative"),
]


def _sheet_registration_basis(project_dir: Path, key: ArtifactKey, reference_count: int) -> ArtifactBasis:
    asset_type, name = key.components
    assert isinstance(asset_type, str)
    assert isinstance(name, str)
    project = _read_json(project_dir / "project.json")
    observation = project_input_observation(project_dir)
    if "/" in name:
        owner, derivative = name.split("/")
        generation_input = derivative_sheet_input(
            project, asset_type="character", owner=owner, derivative=derivative, observation=observation
        )
    else:
        generation_input = asset_sheet_input(project, asset_type=asset_type, name=name, observation=observation)
    assert not generation_input.gaps, generation_input
    assert len(generation_input.references) == reference_count
    with generation_input.freeze(max_reference_images=2, model="m", bind_claims=_unbound) as frozen:
        return frozen.basis


@pytest.mark.parametrize(("key", "reference_count"), _SHEET_TARGETS)
def test_sheet_registration_basis_equals_the_planner_expected_basis(tmp_path: Path, key, reference_count) -> None:
    """提交后模式：资产图四类与衍生资产图，执行器登记依据等于规划器期望依据。"""

    project_dir = _project_dir(tmp_path)
    activate_artifact_target_state(project_dir, bump_schema=False)

    expected = resolve_current_artifact_basis(project_dir, key)

    assert expected is not None
    assert _sheet_registration_basis(project_dir, key, reference_count) == expected


def test_moving_a_shot_keeps_storyboards_current(tmp_path: Path) -> None:

    project_dir = _project_dir(tmp_path / "projects", target_generated=True)
    script_path = project_dir / "scripts" / "episode_1.json"
    script = _read_json(script_path)
    _write_image(project_dir / "storyboards" / "scene_E1S03.png", 10)
    script["title"] = "第一集"
    script["shots"].append(_shot("E1S03", generated_assets={"storyboard_image": "storyboards/scene_E1S03.png"}))
    _write_json(script_path, script)
    activate_artifact_target_state(project_dir, bump_schema=False)

    pm = ProjectManager(str(tmp_path))
    result = ScriptBatchEditor(pm).execute(
        "demo",
        ScriptBatchEditCommand.model_validate(
            {
                "script": "episode_1.json",
                "expected_revision": script_revision(pm.load_script("demo", "episode_1.json")),
                "operations": [{"op": "move_after", "id": "E1S03", "after_id": None}],
            }
        ),
    )

    assert result.success, result.problems
    assert [shot["shot_id"] for shot in _read_json(script_path)["shots"]] == ["E1S03", "E1S01", "E1S02"]
    resolver = ArtifactCurrencyResolver(project_dir)
    statuses = {
        shot_id: resolver.compare(
            ArtifactKey.episode_storyboard(1, shot_id), artifact_path=f"storyboards/scene_{shot_id}.png"
        ).status.value
        for shot_id in ("E1S01", "E1S02", "E1S03")
    }
    assert statuses == {"E1S03": "current", "E1S01": "current", "E1S02": "current"}


def test_only_a_storyboard_using_the_changed_angle_becomes_stale(tmp_path):
    from lib.project.asset_views import AssetViewTarget

    root = _project_dir(tmp_path, target_generated=True)
    project = _read_json(root / "project.json")
    target = AssetViewTarget("character", "张三", "劲装", "side")
    target.select(project)
    _write_image(root / target.path, 9)
    _write_json(root / "project.json", project)
    script_path = root / "scripts/episode_1.json"
    script = _read_json(script_path)
    script["shots"][0]["characters_in_shot"] = ["张三/劲装"]
    script["shots"][1]["reference_views"] = {"张三/劲装": ["side"]}
    _write_json(script_path, script)
    activate_artifact_target_state(root, bump_schema=False)

    def statuses():
        resolver = ArtifactCurrencyResolver(root)
        return [
            resolver.compare(
                ArtifactKey.episode_storyboard(1, item), artifact_path=f"storyboards/scene_{item}.png"
            ).status.value
            for item in ("E1S01", "E1S02")
        ]

    assert statuses() == ["current", "current"]
    _write_image(root / target.path, 12)
    assert statuses() == ["current", "stale"]
