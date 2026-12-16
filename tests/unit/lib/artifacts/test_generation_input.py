"""生成输入 interface：分镜图与宫格的装配序、缺口定性与一次报全、依据与冻结。

观测走执行器的 adapter，配内存清单 adapter；参考图是临时目录里的真实小图。
"""

import hashlib
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from lib.artifacts.artifact_manifest import (
    ArtifactBasis,
    ArtifactInputClaim,
    ArtifactKey,
    ArtifactManifestEntry,
    InMemoryArtifactManifestAdapter,
)
from lib.artifacts.generation_input import (
    GridReferences,
    InputGap,
    InputRefused,
    ManifestInputObservation,
    StoryboardImageInput,
    grid_references,
    storyboard_image_input,
)

TARGET = "E1S02"
_REGISTERED_BASIS = ArtifactBasis.build("test/registered", kind_version=1, inputs={}).digest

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
            _shot("E1S03", segment_break=True),
        ],
    }


class _Fixture:
    """项目目录里的真实小图 + 内存清单：每个用例在其上做一处改动。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.project = _project()
        self.script = _script()
        self.files: set[str] = set()
        self.registered: dict[ArtifactKey, str] = dict(_SHEETS)
        for index, path in enumerate([*_SHEETS.values(), *_ORIGINALS]):
            self.write_image(path, shade=index)

    def write_image(self, relative: str, *, shade: int = 0) -> None:
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (2, 2), (shade * 20 % 256, 64, 128)).save(target, format="PNG")
        self.files.add(relative)

    def remove_file(self, relative: str) -> None:
        (self.root / relative).unlink()
        self.files.discard(relative)

    def observation(self) -> ManifestInputObservation:
        adapter = InMemoryArtifactManifestAdapter(artifacts=set(self.files))
        for key, path in self.registered.items():
            adapter.put_entry(key, ArtifactManifestEntry(artifact_path=path, basis_digest=_REGISTERED_BASIS))
        return ManifestInputObservation(self.root, adapter)

    def assemble(self, resource_id: str = TARGET) -> StoryboardImageInput:
        return storyboard_image_input(
            self.project,
            self.script,
            episode=1,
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


def _identity_binder(
    claims: Sequence[ArtifactInputClaim], content_digests: Mapping[str, str]
) -> tuple[ArtifactInputClaim, ...]:
    return tuple(
        ArtifactInputClaim(
            key=claim.key, artifact_path=claim.artifact_path, content_digest=content_digests[claim.artifact_path]
        )
        for claim in claims
    )


class TestAssemblyOrder:
    def test_products_then_sheets_by_field_then_previous_storyboard(self, tmp_path):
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
            ("previous_storyboard", "storyboard", "E1S01", None),
        ]

    def test_references_are_deduplicated_by_path_keeping_the_first_occurrence(self, tmp_path):
        fixture = _Fixture(tmp_path)
        nfd = unicodedata.normalize("NFD", "张三")
        fixture.project["products"]["杯刷"]["reference_images"] = ["products/refs/保温杯_1.jpg"]
        fixture.target().update(
            characters_in_shot=["张三", nfd],
            products_in_shot=["保温杯", unicodedata.normalize("NFD", "保温杯"), "杯刷"],
        )

        generation_input = _admitted(fixture)

        assert [(ref.visual.logical_id, ref.artifact_path) for ref in generation_input.references] == [
            ("保温杯", "products/保温杯.png"),
            ("保温杯", "products/refs/保温杯_1.jpg"),
            ("张三", "characters/张三.png"),
            ("祠堂", "scenes/祠堂.png"),
            ("玉佩", "props/玉佩.png"),
            ("E1S01", "storyboards/scene_E1S01.png"),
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


def _composed(tmp_path: Path) -> _Fixture:
    fixture = _Fixture(tmp_path)
    fixture.project["content_mode"] = "drama"
    tmp = tmp_path / "candidate.png"
    Image.new("RGB", (90, 160), "navy").save(tmp)
    digest = hashlib.sha256(tmp.read_bytes()).hexdigest()
    relative = f"director/snapshots/{digest}.png"
    (tmp_path / relative).parent.mkdir(parents=True)
    tmp.rename(tmp_path / relative)
    fixture.files.add(relative)
    fixture.script = {
        "episode": 1,
        "content_mode": "drama",
        "scenes": [
            {"scene_id": "E1S01", "generated_assets": {"storyboard_image": "storyboards/scene_E1S01.png"}},
            {
                "scene_id": TARGET,
                "image_prompt": "@[张三]回望@[张三/劲装]",
                "characters_in_scene": ["张三", "张三/劲装"],
                "composition_ref": {
                    "schema_version": 1,
                    "aspect_ratio": "9:16",
                    "image_digest": digest,
                    "scene_digest": "a" * 64,
                    "camera_id": "wide",
                    "mapping": [
                        {"object_id": "a", "proxy": "blue", "name": "张三"},
                        {"object_id": "b", "proxy": "orange", "name": "张三/劲装"},
                    ],
                },
            },
        ],
    }
    return fixture


@pytest.mark.parametrize("segment_break", [False, True])
def test_director_preview_freeze_and_basis_use_final_order(tmp_path, segment_break):
    fixture = _composed(tmp_path)
    item = fixture.script["scenes"][1]
    item["segment_break"] = segment_break
    assembled = _admitted(fixture)
    assert _identities(assembled)[-1] == ("composition", None, None, None)
    preview = assembled.render(max_reference_images=4, model="m")
    assert ("图3为构图参考图" if segment_break else "图4为构图参考图") in preview.prompt
    assert ("只参考色调与连续性" in preview.prompt) == (not segment_break)
    assert "蓝色人偶对应图1" in preview.prompt
    assert "橙色人偶对应图2" in preview.prompt
    with assembled.freeze(max_reference_images=4, model="m", bind_claims=_identity_binder) as frozen:
        assert frozen.prompt == preview.prompt
        assert frozen.basis.digest == assembled.expected_basis().digest
    ref = item["composition_ref"]
    ref["scene_digest"] = "b" * 64
    ref["mapping"].reverse()
    assert _admitted(fixture).expected_basis().digest == frozen.basis.digest
    a, b = ref["mapping"]
    a["name"], b["name"] = b["name"], a["name"]
    assert _admitted(fixture).expected_basis().digest != frozen.basis.digest


def test_director_image_only_and_digest_change_before_freeze(tmp_path):
    from lib.backends.image_errors import ImageCapabilityError

    fixture = _composed(tmp_path)
    item = fixture.script["scenes"][1]
    item.update(segment_break=True, characters_in_scene=[], image_prompt="空镜")
    item["composition_ref"]["mapping"] = []
    assembled = _admitted(fixture)
    assert len(assembled.references) == 1
    with pytest.raises(ImageCapabilityError) as err:
        assembled.render(max_reference_images=0, model="m")
    assert err.value.params["names"] == "构图参考图"
    fixture.write_image(assembled.references[-1].artifact_path)
    with pytest.raises(ImageCapabilityError):
        assembled.freeze(max_reference_images=1, model="m", bind_claims=_identity_binder)
    refusal = fixture.assemble().refusal
    assert refusal is not None
    assert refusal.codes == ("director_composition_invalid",)


@pytest.mark.parametrize("change", ["aspect", "binding", "missing", "duplicate"])
def test_director_invalid_composition_is_a_gap_not_an_optional_reference(tmp_path, change):
    fixture = _composed(tmp_path)
    ref = fixture.script["scenes"][1]["composition_ref"]
    if change == "aspect":
        ref["aspect_ratio"] = "16:9"
    elif change == "binding":
        ref["mapping"][0]["name"] = "不存在"
    elif change == "missing":
        ref["image_digest"] = "e" * 64
    else:
        ref["mapping"][1]["proxy"] = "blue"
    assembled = fixture.assemble()
    assert assembled.refusal is not None
    assert assembled.refusal.codes == ("director_composition_invalid",)
    assembled.expected_basis()


class TestFreeze:
    def test_claims_are_bound_to_the_frozen_bytes(self, tmp_path):
        fixture = _Fixture(tmp_path)
        generation_input = _admitted(fixture)

        with generation_input.freeze(max_reference_images=None, model="m", bind_claims=_identity_binder) as frozen:
            frozen_digests = [visual.content_digest for visual in frozen.references.visual_references]
            claimed = {claim.artifact_path: claim.content_digest for claim in frozen.claims}

        claimable = [ref for ref in generation_input.references if ref.claim is not None]
        assert [claim.key for claim in frozen.claims] == [ref.claim.key for ref in claimable if ref.claim]
        assert claimed == {
            ref.artifact_path: digest
            for ref, digest in zip(generation_input.references, frozen_digests, strict=True)
            if ref.claim is not None
        }

    def test_preview_and_execution_reject_excess_including_previous_storyboard(self, tmp_path):
        from lib.backends.image_errors import ImageCapabilityError

        generation_input = _admitted(_Fixture(tmp_path))
        with pytest.raises(ImageCapabilityError) as preview:
            generation_input.render(max_reference_images=5, model="m")
        with pytest.raises(ImageCapabilityError) as execution:
            generation_input.freeze(max_reference_images=5, model="m", bind_claims=_identity_binder)
        assert preview.value.code == execution.value.code == "image_reference_images_exceeded"
        assert preview.value.params == execution.value.params
        assert preview.value.params == {
            "model": "m",
            "count": 6,
            "limit": 5,
            "names": "E1S01",
            "previous_storyboard": "E1S01",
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
