"""生成输入 interface：分镜图与宫格的装配序、缺口定性与一次报全、依据与冻结。

观测走执行器的 adapter，配内存清单 adapter；参考图是临时目录里的真实小图。
"""

import hashlib
import unicodedata
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from lib.artifacts.artifact_manifest import ArtifactInputClaim, ArtifactKey
from lib.artifacts.generation_input import (
    GridReferences,
    InputGap,
    InputRefused,
    StoryboardImageInput,
    grid_references,
    storyboard_image_input,
)
from tests.unit.lib.artifacts.generation_input_support import GenerationImages, bind_claims

TARGET = "E1S02"

_SHEETS: dict[ArtifactKey, str] = {
    ArtifactKey.asset_sheet("character", "张三"): "characters/张三.png",
    ArtifactKey.asset_sheet("character", "张三/劲装"): "characters/derivatives/张三/劲装.png",
    ArtifactKey.asset_sheet("scene", "祠堂"): "scenes/祠堂.png",
    ArtifactKey.asset_sheet("prop", "玉佩"): "props/玉佩.png",
    ArtifactKey.asset_sheet("product", "保温杯"): "products/保温杯.png",
    ArtifactKey.episode_storyboard(1, "E1S01"): "storyboards/scene_E1S01.png",
}
_ORIGINALS = ("products/refs/保温杯_1.jpg", "products/refs/杯刷_1.jpg")


def _project() -> dict[str, Any]:
    return {
        "content_mode": "ad",
        "aspect_ratio": "9:16",
        "style": "Anime",
        "style_description": "cinematic",
        "characters": {
            "张三": {
                "description": "hero",
                "character_sheet": "characters/张三.png",
                "derivatives": {
                    "劲装": {"description": "劲装", "character_sheet": "characters/derivatives/张三/劲装.png"},
                },
            },
        },
        "scenes": {"祠堂": {"description": "temple", "scene_sheet": "scenes/祠堂.png"}},
        "props": {"玉佩": {"description": "jade", "prop_sheet": "props/玉佩.png"}},
        "products": {
            "保温杯": {"product_sheet": "products/保温杯.png", "reference_images": ["products/refs/保温杯_1.jpg"]},
            "杯刷": {"product_sheet": "", "reference_images": ["products/refs/杯刷_1.jpg"]},
            "杯垫": {"product_sheet": "", "reference_images": []},
        },
    }


def _shot(shot_id: str, **fields: Any) -> dict[str, Any]:
    shot: dict[str, Any] = {
        "shot_id": shot_id,
        "image_prompt": "@[保温杯]放在@[祠堂]的供桌上",
        "characters_in_shot": [],
        "scenes": [],
        "props": [],
        "products_in_shot": [],
    }
    shot.update(fields)
    return shot


def _script(**target_fields: Any) -> dict[str, Any]:
    target = {
        "characters_in_shot": ["张三/劲装"],
        "scenes": ["祠堂"],
        "props": ["玉佩"],
        "products_in_shot": ["保温杯"],
        **target_fields,
    }
    return {
        "episode": 1,
        "content_mode": "ad",
        "shots": [
            _shot("E1S01", generated_assets={"storyboard_image": "storyboards/scene_E1S01.png"}),
            _shot(TARGET, **target),
            _shot("E1S03"),
        ],
    }


class _Fixture(GenerationImages):
    def __init__(self, root: Path) -> None:
        super().__init__(root, _SHEETS, _ORIGINALS)
        self.project = _project()
        self.script = _script()

    def assemble(self, resource_id: str = TARGET) -> StoryboardImageInput:
        return storyboard_image_input(
            self.project,
            self.script,
            resource_id=resource_id,
            observation=self.observation(),
        )

    def target(self) -> dict[str, Any]:
        return self.script["shots"][1]


def _admitted(fixture: _Fixture, resource_id: str = TARGET) -> StoryboardImageInput:
    result = fixture.assemble(resource_id)
    assert not result.gaps, result
    return result


def _identities(generation_input: StoryboardImageInput) -> list[tuple[str, str | None, str | None, str | None]]:
    return [
        (ref.visual.role, ref.visual.logical_type, ref.visual.logical_id, ref.visual.kind)
        for ref in generation_input.references
    ]


class TestAssemblyOrder:
    def test_products_then_sheets_by_field_only(self, tmp_path):
        fixture = _Fixture(tmp_path)
        fixture.target()["products_in_shot"] = ["保温杯", "杯刷", "杯垫"]

        generation_input = _admitted(fixture)

        assert _identities(generation_input) == [
            ("asset_sheet", "product", "保温杯", "sheet"),
            ("source", "product", "保温杯", "original"),
            ("source", "product", "杯刷", "original"),
            ("asset_sheet", "character", "张三/劲装", "sheet"),
            ("asset_sheet", "scene", "祠堂", "sheet"),
            ("asset_sheet", "prop", "玉佩", "sheet"),
        ]

    def test_references_are_deduplicated_by_path_keeping_the_first_occurrence(self, tmp_path):
        fixture = _Fixture(tmp_path)
        name = "José"
        nfd = unicodedata.normalize("NFD", name)
        assert nfd != name
        fixture.project["characters"][name] = fixture.project["characters"].pop("张三")
        fixture.registered[ArtifactKey.asset_sheet("character", name)] = fixture.registered.pop(
            ArtifactKey.asset_sheet("character", "张三")
        )
        fixture.project["products"]["杯刷"]["reference_images"] = ["products/refs/保温杯_1.jpg"]
        fixture.target().update(characters_in_shot=[nfd, name], products_in_shot=["保温杯", "保温杯", "杯刷"])

        generation_input = _admitted(fixture)

        assert [(ref.visual.logical_id, ref.artifact_path) for ref in generation_input.references] == [
            ("保温杯", "products/保温杯.png"),
            ("保温杯", "products/refs/保温杯_1.jpg"),
            (name, "characters/张三.png"),
            ("祠堂", "scenes/祠堂.png"),
            ("玉佩", "props/玉佩.png"),
        ]


def _unset_sheet(fixture: _Fixture, bucket: str, name: str, field: str) -> None:
    fixture.project[bucket][name][field] = ""


_GAP_CASES: list[tuple[str, Callable[[_Fixture], object], list[InputGap]]] = [
    (
        "unregistered-asset",
        lambda f: f.target().update(characters_in_shot=["李四"]),
        [InputGap("reference_asset_unregistered", "character", "李四")],
    ),
    (
        "unregistered-derivative",
        lambda f: f.target().update(characters_in_shot=["张三/便装"]),
        [InputGap("reference_asset_unregistered", "character", "张三/便装")],
    ),
    (
        "unregistered-product",
        lambda f: f.target().update(products_in_shot=["不存在的商品"]),
        [InputGap("reference_asset_unregistered", "product", "不存在的商品")],
    ),
    (
        "scene-without-sheet",
        lambda f: _unset_sheet(f, "scenes", "祠堂", "scene_sheet"),
        [InputGap("reference_asset_missing", "scene", "祠堂")],
    ),
    (
        "sheet-file-missing",
        lambda f: f.remove_file("props/玉佩.png"),
        [InputGap("reference_asset_missing", "prop", "玉佩")],
    ),
    (
        "sheet-not-in-manifest",
        lambda f: f.registered.pop(ArtifactKey.asset_sheet("character", "张三/劲装")),
        [InputGap("reference_asset_missing", "character", "张三/劲装")],
    ),
    (
        "sheet-registered-at-another-path",
        lambda f: f.registered.update({ArtifactKey.asset_sheet("scene", "祠堂"): "scenes/旧祠堂.png"}),
        [InputGap("reference_asset_missing", "scene", "祠堂")],
    ),
    (
        "sheet-path-escapes-project",
        lambda f: f.project["scenes"]["祠堂"].update(scene_sheet="../祠堂.png"),
        [InputGap("reference_asset_missing", "scene", "祠堂")],
    ),
    (
        "product-sheet-declared-but-unavailable",
        lambda f: f.remove_file("products/保温杯.png"),
        [InputGap("reference_asset_missing", "product", "保温杯")],
    ),
    (
        "product-original-unreadable",
        lambda f: f.remove_file("products/refs/保温杯_1.jpg"),
        [InputGap("asset_original_missing", "product", "保温杯")],
    ),
    (
        "prompt-pending",
        lambda f: f.target().update(image_prompt=None),
        [InputGap("script_prompt_pending", None, TARGET)],
    ),
]


class TestGaps:
    @pytest.mark.parametrize(("mutate", "expected"), [pytest.param(m, e, id=i) for i, m, e in _GAP_CASES])
    def test_each_gap_refuses_with_its_code(self, tmp_path, mutate, expected):
        fixture = _Fixture(tmp_path)
        mutate(fixture)

        assert fixture.assemble().refusal == InputRefused(reasons=tuple(expected))

    def test_all_gaps_are_reported_at_once_in_assembly_order(self, tmp_path):
        fixture = _Fixture(tmp_path)
        fixture.target().update(
            image_prompt=None,
            characters_in_shot=["李四", "张三/劲装"],
            products_in_shot=["保温杯", "杯刷"],
        )
        fixture.remove_file("products/refs/杯刷_1.jpg")
        fixture.remove_file("products/保温杯.png")
        fixture.registered.pop(ArtifactKey.asset_sheet("character", "张三/劲装"))
        _unset_sheet(fixture, "props", "玉佩", "prop_sheet")

        refused = fixture.assemble().refusal

        assert refused == InputRefused(
            reasons=(
                InputGap("script_prompt_pending", None, TARGET),
                InputGap("reference_asset_missing", "product", "保温杯"),
                InputGap("asset_original_missing", "product", "杯刷"),
                InputGap("reference_asset_unregistered", "character", "李四"),
                InputGap("reference_asset_missing", "character", "张三/劲装"),
                InputGap("reference_asset_missing", "prop", "玉佩"),
            )
        )

    def test_a_malformed_reference_field_is_structural_damage(self, tmp_path):
        fixture = _Fixture(tmp_path)
        fixture.target()["products_in_shot"] = "保温杯"

        with pytest.raises(ValueError, match="products_in_shot"):
            fixture.assemble()


class TestFreeze:
    def test_temporary_material_is_declared_and_frozen_once_without_changing_basis(self, tmp_path):
        from lib.artifacts.visual_artifact_provenance import VisualReference
        from lib.backends.image_errors import ImageCapabilityError

        generation_input = _admitted(_Fixture(tmp_path))
        extra = VisualReference(tmp_path / _ORIGINALS[1], "source", "material", "temporary", kind="original")
        slots = (generation_input.references[0].visual, extra, extra)
        rendered = generation_input.render(max_reference_images=6, model="m", extra_slots=slots)
        assert len(rendered.references) == 6
        assert rendered.references[-1] == extra
        assert "图6为补充参考图" in rendered.prompt
        with generation_input.freeze(
            max_reference_images=6, model="m", bind_claims=bind_claims, extra_slots=slots
        ) as frozen:
            assert frozen.prompt == rendered.prompt
            assert len(frozen.references.reference_images or []) == 6
            assert frozen.references.visual_references[-1].path.read_bytes() == extra.path.read_bytes()
            assert frozen.basis == generation_input.expected_basis()
        with pytest.raises(ImageCapabilityError) as preview:
            generation_input.render(max_reference_images=5, model="m", extra_slots=slots)
        with pytest.raises(ImageCapabilityError) as execution:
            generation_input.freeze(max_reference_images=5, model="m", bind_claims=bind_claims, extra_slots=slots)
        assert preview.value.params == execution.value.params
        assert preview.value.params["names"] == "temporary"

    def test_claims_are_bound_to_the_frozen_bytes(self, tmp_path):
        fixture = _Fixture(tmp_path)
        generation_input = _admitted(fixture)

        with generation_input.freeze(max_reference_images=None, model="m", bind_claims=bind_claims) as frozen:
            keys = [
                ArtifactKey.asset_sheet("product", "保温杯"),
                ArtifactKey.asset_sheet("character", "张三/劲装"),
                ArtifactKey.asset_sheet("scene", "祠堂"),
                ArtifactKey.asset_sheet("prop", "玉佩"),
            ]
            frozen_digests = {
                ref.artifact_path: visual.content_digest
                for ref, visual in zip(generation_input.references, frozen.references.visual_references, strict=True)
            }
            for claim, key in zip(frozen.claims, keys, strict=True):
                path = _SHEETS[key]
                assert claim.key == key
                assert claim.artifact_path == path
                assert (
                    claim.content_digest
                    == frozen_digests[path]
                    == hashlib.sha256((tmp_path / path).read_bytes()).hexdigest()
                )

    def test_preview_and_execution_reject_excess_explicit_inputs(self, tmp_path):
        from lib.backends.image_errors import ImageCapabilityError

        generation_input = _admitted(_Fixture(tmp_path))
        with pytest.raises(ImageCapabilityError) as preview:
            generation_input.render(max_reference_images=4, model="m")
        with pytest.raises(ImageCapabilityError) as execution:
            generation_input.freeze(max_reference_images=4, model="m", bind_claims=bind_claims)
        assert preview.value.code == execution.value.code == "image_reference_images_exceeded"
        assert preview.value.params == execution.value.params
        assert preview.value.params == {
            "model": "m",
            "count": 5,
            "limit": 4,
            "names": "玉佩",
        }


def _grid(fixture: _Fixture, member_ids: Sequence[str]) -> GridReferences:
    return grid_references(fixture.project, fixture.script, member_ids=member_ids, observation=fixture.observation())


class TestGridReferences:
    def test_member_sheets_are_unioned_in_member_order_without_products_or_previous_storyboard(self, tmp_path):
        fixture = _Fixture(tmp_path)
        fixture.script["shots"][0].update(characters_in_shot=["张三"], props=["玉佩"], products_in_shot=["保温杯"])

        references = _grid(fixture, ["E1S01", TARGET])

        assert not references.gaps
        assert [
            (ref.visual.logical_type, ref.visual.logical_id, ref.artifact_path) for ref in references.references
        ] == [
            ("character", "张三", "characters/张三.png"),
            ("prop", "玉佩", "props/玉佩.png"),
            ("character", "张三/劲装", "characters/derivatives/张三/劲装.png"),
            ("scene", "祠堂", "scenes/祠堂.png"),
        ]
        assert references.references[2].claim == ArtifactInputClaim(
            key=ArtifactKey.asset_sheet("character", "张三/劲装"),
            artifact_path="characters/derivatives/张三/劲装.png",
        )


def test_character_views_drive_claims_grid_numbering_and_currency(tmp_path):
    from lib.script.grid.prompt_builder import build_grid_prompt

    fixture = _Fixture(tmp_path)
    name = "张三/劲装"
    key = ArtifactKey.asset_view("character", name, "back")
    path = "characters/back.png"
    fixture.project["characters"]["张三"]["derivatives"]["劲装"]["views"] = {"back": path}
    fixture.target().update(products_in_shot=[], scenes=[], props=[], image_prompt="@[张三/劲装]回头")
    base = _admitted(fixture)
    fixture.target()["reference_views"] = {name: ["front", "back"]}
    (tmp_path / path).write_bytes(b"first")
    assert _admitted(fixture).expected_basis() == base.expected_basis()
    fixture.registered[key] = path
    fixture.files.add(path)
    selected = _admitted(fixture)
    assert selected.references[1].claim == ArtifactInputClaim(key=key, artifact_path=path)
    prompt = selected.render(max_reference_images=None, model="test").prompt
    assert "图1（正面）、图2（背面）为同一角色参考图" in prompt
    assert "图1回头" in prompt
    basis = selected.expected_basis()
    (tmp_path / path).write_bytes(b"changed")
    assert _admitted(fixture).expected_basis() != basis
    fixture.target()["reference_views"] = {name: ["back"]}
    assert "图1为角色参考图（背面）" in _admitted(fixture).render(max_reference_images=None, model="test").prompt
    first = fixture.script["shots"][0]
    first.update(characters_in_shot=[name], image_prompt="@[张三/劲装]看镜头")
    grid = grid_references(
        fixture.project, fixture.script, member_ids=["E1S01", TARGET], observation=fixture.observation()
    )
    assert [ref.visual.kind for ref in grid.references] == ["sheet", "view:back"]
    prompt = build_grid_prompt(
        scenes=[first, fixture.target()],
        id_field="shot_id",
        rows=1,
        cols=2,
        style="",
        style_description="",
        references=[ref.visual for ref in grid.references],
    )
    assert "图1看镜头" in prompt
    assert "图2回头" in prompt
    fixture.remove_file(path)
    assert _admitted(fixture).expected_basis() == base.expected_basis()


def test_grid_cell_angle_is_part_of_the_basis_even_with_the_same_image_union():
    from lib.artifacts.visual_artifact_provenance import GridStoryboardVisual, build_grid_composite_visual_basis

    def basis(first, second):
        return build_grid_composite_visual_basis(
            group_id="grid",
            members=[
                GridStoryboardVisual.from_item(
                    str(i), _shot(str(i), characters_in_shot=["张三"], reference_views={"张三": [slot]} if slot else {})
                )
                for i, slot in enumerate((first, second))
            ],
            rows=1,
            columns=2,
            style="",
            grid_aspect_ratio="3:2",
        )

    assert basis(None, "side") == basis("front", "side")
    assert basis("front", "side") != basis("side", "front")
