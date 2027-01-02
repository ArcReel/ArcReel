"""生成输入 interface：资产图与衍生资产图的参考图、缺口定性、画布比例与冻结。

观测走执行器的 adapter，配内存清单 adapter；参考图是临时目录里的真实小图。
"""

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from lib.artifacts.artifact_manifest import ArtifactInputClaim, ArtifactKey
from lib.artifacts.generation_input import (
    AssetSheetInput,
    DerivativeSheetInput,
    InputGap,
    asset_sheet_input,
    derivative_sheet_input,
)
from lib.backends.image_errors import ImageCapabilityError
from tests.unit.lib.artifacts.generation_input_support import GenerationImages, bind_claims

_OWNER_SHEET = "characters/张三.png"
_ORIGINALS = (
    "characters/refs/张三.png",
    "products/refs/保温杯_1.jpg",
    "products/refs/保温杯_2.jpg",
)


def _project() -> dict[str, Any]:
    return {
        "style": "Anime",
        "style_description": "cinematic",
        "characters": {
            "张三": {
                "description": "hero",
                "reference_image": "characters/refs/张三.png",
                "character_sheet": _OWNER_SHEET,
                "derivatives": {"劲装": {"description": " 换上劲装 ", "character_sheet": ""}},
            },
            "李四": {"description": "sidekick", "reference_image": ""},
        },
        "scenes": {"祠堂": {"description": "temple"}},
        "props": {"玉佩": {"description": "jade"}},
        "products": {
            "保温杯": {
                "description": "不锈钢保温杯",
                "reference_images": ["products/refs/保温杯_1.jpg", "products/refs/保温杯_2.jpg"],
            },
        },
    }


class _Fixture(GenerationImages):
    def __init__(self, root: Path) -> None:
        super().__init__(root, {ArtifactKey.asset_sheet("character", "张三"): _OWNER_SHEET}, _ORIGINALS)
        self.project = _project()

    def sheet(self, asset_type: str, name: str) -> AssetSheetInput:
        return asset_sheet_input(self.project, asset_type=asset_type, name=name, observation=self.observation())

    def derivative(self, owner: str = "张三", derivative: str = "劲装") -> DerivativeSheetInput:
        return derivative_sheet_input(
            self.project, asset_type="character", owner=owner, derivative=derivative, observation=self.observation()
        )


def _references(generation_input: AssetSheetInput | DerivativeSheetInput) -> list[tuple[str, str, str | None]]:
    return [(ref.artifact_path, ref.visual.role, ref.visual.kind) for ref in generation_input.references]


class TestAssetSheetReferences:
    @pytest.mark.parametrize(
        ("asset_type", "name", "expected"),
        [
            pytest.param(
                "character", "张三", [("characters/refs/张三.png", "source", "original")], id="character-one-original"
            ),
            pytest.param("character", "李四", [], id="character-no-original"),
            pytest.param(
                "product",
                "保温杯",
                [
                    ("products/refs/保温杯_1.jpg", "source", "original"),
                    ("products/refs/保温杯_2.jpg", "source", "original"),
                ],
                id="product-all-originals",
            ),
            pytest.param("scene", "祠堂", [], id="scene-text-only"),
            pytest.param("prop", "玉佩", [], id="prop-text-only"),
        ],
    )
    def test_originals_by_asset_type(self, tmp_path, asset_type, name, expected):
        result = _Fixture(tmp_path).sheet(asset_type, name)

        assert not result.gaps, result
        assert _references(result) == expected
        assert all(ref.claim is None for ref in result.references)
        assert result.canvas_ratio == ("3:4" if asset_type == "character" else "16:9")


_ASSET_GAP_CASES: list[tuple[str, Callable[[_Fixture], object], str, str, list[InputGap]]] = [
    (
        "character-original-missing",
        lambda f: f.remove_file("characters/refs/张三.png"),
        "character",
        "张三",
        [InputGap("asset_original_missing", "character", "张三")],
    ),
    (
        "product-one-of-many-originals-missing",
        lambda f: f.remove_file("products/refs/保温杯_2.jpg"),
        "product",
        "保温杯",
        [InputGap("asset_original_missing", "product", "保温杯")],
    ),
    (
        "unsafe-original-path",
        lambda f: f.project["characters"]["张三"].__setitem__("reference_image", "../outside.png"),
        "character",
        "张三",
        [InputGap("asset_original_missing", "character", "张三")],
    ),
    (
        "empty-description",
        lambda f: f.project["scenes"]["祠堂"].__setitem__("description", "   "),
        "scene",
        "祠堂",
        [InputGap("asset_description_required", "scene", "祠堂")],
    ),
    (
        "description-and-original-reported-together",
        lambda f: (
            f.project["products"]["保温杯"].__setitem__("description", ""),
            f.remove_file("products/refs/保温杯_1.jpg"),
        ),
        "product",
        "保温杯",
        [
            InputGap("asset_description_required", "product", "保温杯"),
            InputGap("asset_original_missing", "product", "保温杯"),
        ],
    ),
]


class TestAssetSheetGaps:
    @pytest.mark.parametrize(
        ("mutate", "asset_type", "name", "expected"),
        [pytest.param(*case[1:], id=case[0]) for case in _ASSET_GAP_CASES],
    )
    def test_refusals(self, tmp_path, mutate, asset_type, name, expected):
        fixture = _Fixture(tmp_path)
        mutate(fixture)

        result = fixture.sheet(asset_type, name).refusal

        assert result is not None
        assert list(result.reasons) == expected


class TestDerivativeSheet:
    def test_owner_sheet_is_the_only_reference_with_a_claim(self, tmp_path):
        result = _Fixture(tmp_path).derivative()

        assert not result.gaps, result
        assert _references(result) == [(_OWNER_SHEET, "derivative_source", "sheet")]
        [reference] = result.references
        assert reference.claim == ArtifactInputClaim(
            key=ArtifactKey.asset_sheet("character", "张三"), artifact_path=_OWNER_SHEET
        )
        assert result.canvas_ratio == "3:4"
        assert "换上劲装" in result.render(max_reference_images=None, model="m").prompt

    @pytest.mark.parametrize(
        ("mutate", "expected"),
        [
            pytest.param(
                lambda f: f.project["characters"]["张三"].__setitem__("character_sheet", ""),
                [InputGap("derivative_owner_sheet_missing", "character", "张三")],
                id="owner-sheet-undeclared",
            ),
            pytest.param(
                lambda f: f.remove_file(_OWNER_SHEET),
                [InputGap("derivative_owner_sheet_missing", "character", "张三")],
                id="owner-sheet-file-gone",
            ),
            pytest.param(
                lambda f: f.registered.clear(),
                [InputGap("derivative_owner_sheet_missing", "character", "张三")],
                id="owner-sheet-unregistered",
            ),
            pytest.param(
                lambda f: f.project["characters"]["张三"]["derivatives"]["劲装"].__setitem__("description", ""),
                [InputGap("derivative_description_required", "character", "劲装")],
                id="change-description-missing",
            ),
            pytest.param(
                lambda f: (
                    f.project["characters"]["张三"]["derivatives"]["劲装"].__setitem__("description", None),
                    f.remove_file(_OWNER_SHEET),
                ),
                [
                    InputGap("derivative_description_required", "character", "劲装"),
                    InputGap("derivative_owner_sheet_missing", "character", "张三"),
                ],
                id="both-reported-together",
            ),
        ],
    )
    def test_refusals(self, tmp_path, mutate, expected):
        fixture = _Fixture(tmp_path)
        mutate(fixture)

        result = fixture.derivative().refusal

        assert result is not None
        assert list(result.reasons) == expected
        basis = fixture.derivative().expected_basis()
        assert json.loads(basis.normalized_bytes())["inputs"]["absent"] == [gap.evidence() for gap in expected]


class TestFreeze:
    def test_freeze_rejects_over_limit_references(self, tmp_path):
        result = _Fixture(tmp_path).sheet("product", "保温杯")
        assert not result.gaps

        with pytest.raises(ImageCapabilityError) as exc:
            result.freeze(max_reference_images=1, model="m", bind_claims=bind_claims)
        assert exc.value.code == "image_reference_images_exceeded"
        assert exc.value.params["count"] == len(result.references)

    def test_derivative_claim_is_bound_to_frozen_bytes(self, tmp_path):
        result = _Fixture(tmp_path).derivative()
        assert not result.gaps

        with result.freeze(max_reference_images=None, model="m", bind_claims=bind_claims) as frozen:
            assert frozen.basis == result.expected_basis()
            [claim] = frozen.claims
            assert claim.content_digest == hashlib.sha256((tmp_path / _OWNER_SHEET).read_bytes()).hexdigest()


def test_views_and_optional_face_anchor(tmp_path):
    from lib.artifacts.generation_input import asset_view_input
    from lib.project.asset_views import AssetViewTarget
    from lib.project.resource_paths import resource_of_path

    target = AssetViewTarget("character", "张三", None, "closeup")
    derivative = AssetViewTarget("character", "张三", "closeup", "closeup")
    assert target.path != derivative.path
    for view in (target, derivative):
        assert ArtifactKey.decode(view.artifact_key.encode()) == view.artifact_key
        assert resource_of_path(view.path) == (view.resource_type, view.resource_id)
        assert AssetViewTarget.from_resource(view.resource_type, view.resource_id) == view
    with pytest.raises(ValueError, match="Invalid asset view slot"):
        AssetViewTarget("scene", "家", None, "back")
    fixtures = GenerationImages(
        tmp_path, {ArtifactKey.asset_sheet("character", "张三"): _OWNER_SHEET, target.artifact_key: target.path}, []
    )
    project = _project()
    project["characters"]["张三"]["views"] = {"closeup": target.path}
    angle = asset_view_input(project, target=target, observation=fixtures.observation())
    with angle.freeze(max_reference_images=1, model="m", bind_claims=bind_claims) as frozen:
        assert frozen.basis == angle.expected_basis()
        assert frozen.claims[0].key == ArtifactKey.asset_sheet("character", "张三")
    look = derivative_sheet_input(
        project, asset_type="character", owner="张三", derivative="劲装", observation=fixtures.observation()
    )
    for limit in (1, 2):
        with look.freeze(max_reference_images=limit, model="m", bind_claims=bind_claims) as frozen:
            assert frozen.basis == look.expected_basis(max_reference_images=limit)
            assert len(frozen.claims) == limit
            assert ("第二张图" in frozen.prompt) == (limit == 2)
