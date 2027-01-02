"""生成输入：一个生成环节为一个目标按项目现状备齐的内容输入。

执行器、目标态规划器与最终提示词预览从同一份生成输入取参考图装配与缺口判定（见
``GLOSSARY.md``「生成输入」与 ADR 0009）：

- 入口函数总是返回生成输入：已有的输入值加上全部缺口（ADR 0009）。缺口只拦生成——
  执行器与预览取 :attr:`ImageGenerationInput.refusal`，有缺口时它是 :class:`InputRefused`，执行器
  在服务端经唯一的翻译函数转成错误码；规划器照常取期望依据，缺的项在依据里记为缺席。
- 入口函数按生成环节分：分镜图 :func:`storyboard_image_input`、资产图 :func:`asset_sheet_input`、
  衍生资产图 :func:`derivative_sheet_input`，成立的生成输入同形，各带类型化的 semantics。
- 期望依据只经 ``expected_basis()`` 取得，登记依据只经 ``freeze()`` 取得，两者走同一个私有
  构造器 :func:`_visual_basis`，一致由构造保证（ADR 0012）。``freeze()`` 只接受没有
  缺口的生成输入，输入完整时期望依据与今天逐字节相同。
- 参考图集按装配序完整记录。超出模型上限时，预览与执行都拒绝该次生成。

本模块只经 :class:`InputObservation` 这一个 seam 读项目现状：不 import 服务端，也不调用
时效解析器——规划器调用它时不会递归回到自己。
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol

from lib.artifacts.artifact_manifest import (
    ArtifactBasis,
    ArtifactInputClaim,
    ArtifactKey,
    ArtifactManifestAdapter,
    ArtifactManifestEntry,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.image_reference_snapshot import FrozenImageReferences, freeze_image_references
from lib.artifacts.input_gap import InputGap
from lib.artifacts.video_visual_provenance import resolve_video_aspect_ratio
from lib.artifacts.visual_artifact_provenance import (
    VisualReference,
    build_asset_sheet_visual_basis,
    build_storyboard_image_visual_basis,
    project_basis_records_asset_names,
)
from lib.project.asset_derivatives import (
    DERIVATIVE_SOURCE_KIND,
    DERIVATIVE_SOURCE_ROLE,
    build_derivative_sheet_basis,
)
from lib.project.asset_types import ASSET_SPECS, DERIVATIVES_FIELD, AssetSpec, asset_name_comparison_key
from lib.project.asset_views import VIEWS_FIELD, AssetViewTarget, build_asset_view_basis
from lib.prompts.prompt_builders import (
    build_asset_view_prompt,
    build_character_prompt,
    build_derivative_prompt,
    build_product_prompt,
    build_prop_prompt,
    build_scene_prompt,
    render_storyboard_image_prompt,
)
from lib.prompts.reference_image_numbering import require_reference_image_limit
from lib.references.reference_admission import SHEET_MISSING_CODE, UNREGISTERED_REFERENCE_CODE
from lib.references.reference_catalog import ReferenceCatalog, build_reference_catalog
from lib.references.subject_references import (
    PRIMARY_VIEW_SLOT,
    SubjectReferenceImage,
    normalize_reference_views,
    subject_references,
)
from lib.script.script_models import ShotReference, get_generated_assets
from lib.script.shot_references import ShotReferenceError, ShotReferences
from lib.script.storyboard_sequence import find_storyboard_item, get_storyboard_items

ORIGINAL_MISSING_CODE = "asset_original_missing"

PROMPT_PENDING_CODE = "script_prompt_pending"

ASSET_DESCRIPTION_REQUIRED_CODE = "asset_description_required"

DERIVATIVE_DESCRIPTION_REQUIRED_CODE = "derivative_description_required"

DERIVATIVE_OWNER_SHEET_MISSING_CODE = "derivative_owner_sheet_missing"


@dataclass(frozen=True, slots=True)
class ObservedFile:
    """一个在场的项目文件。

    ``artifact_path`` 是规范的项目相对路径（登记与 claim 用它），``path`` 是读取当前字节的
    绝对路径；两者在待提交改名时可以指向不同位置。``content_digest`` 由需要稳定性证据的观测方
    给出，其余观测方留空、由依据构造时现算。
    """

    artifact_path: str
    path: Path
    content_digest: str | None = None


class InputObservation(Protocol):
    """生成输入读项目现状的唯一 seam。"""

    @property
    def project_dir(self) -> Path: ...

    def observe(self, artifact_path: str) -> ObservedFile | None:
        """文件在场且路径安全时返回观测结果，否则返回 ``None``。"""
        ...

    def registered(self, key: ArtifactKey) -> ArtifactManifestEntry | None:
        """该键在产物清单里的登记条目；未登记返回 ``None``。"""
        ...


class ManifestInputObservation:
    """执行器与预览用的观测：按产物清单 adapter 读登记条目、观测文件存在，不算内容摘要。

    一个实例服务一次装配。
    """

    def __init__(self, project_dir: Path, manifest: ArtifactManifestAdapter) -> None:
        self.project_dir = project_dir
        self._manifest = manifest
        self._entries: Mapping[ArtifactKey, ArtifactManifestEntry] | None = None

    def observe(self, artifact_path: str) -> ObservedFile | None:
        observation = self._manifest.inspect_artifact(artifact_path)
        if observation.blocker is not None or not observation.present:
            return None
        return ObservedFile(
            artifact_path=observation.artifact_path,
            path=self.project_dir.joinpath(*Path(observation.artifact_path).parts),
        )

    def registered(self, key: ArtifactKey) -> ArtifactManifestEntry | None:
        if self._entries is None:
            self._entries = self._manifest.snapshot_entries()
        return self._entries.get(key)


def project_input_observation(project_dir: Path) -> ManifestInputObservation:
    """基于项目目录里产物清单的观测。"""

    resolved = Path(project_dir).resolve(strict=True)
    return ManifestInputObservation(resolved, ProjectArtifactManifestAdapter(resolved))


@dataclass(frozen=True, slots=True)
class InputRefused:
    """该目标的全部缺口：语义缺口在前，引用缺口按装配序，逐项去重。"""

    reasons: tuple[InputGap, ...]

    def __post_init__(self) -> None:
        if not self.reasons:
            raise ValueError("a refused generation input must carry at least one gap")

    @property
    def codes(self) -> tuple[str, ...]:
        """按首次出现去重的缺口码。"""

        return tuple(dict.fromkeys(gap.code for gap in self.reasons))


@dataclass(frozen=True, slots=True)
class AssembledReference:
    """装配序里的一张参考图。

    ``visual`` 携带逻辑身份与当前读取路径，``artifact_path`` 是规范相对路径；``claim`` 是
    判定可用时同时产出的候选 input claim，原图不是登记产物，没有 claim。
    """

    visual: VisualReference
    artifact_path: str
    claim: ArtifactInputClaim | None = None


@dataclass(frozen=True, slots=True)
class StoryboardImageSemantics:
    """分镜图的语义输入。"""

    resource_id: str
    image_prompt: object
    style: str
    style_description: str
    asset_names: bool = False


@dataclass(frozen=True, slots=True)
class AssetSheetSemantics:
    """资产图的语义输入：描述只取项目里存储的条目。``name`` 在比对坐标系中。"""

    asset_type: str
    name: str
    description: str
    style: str
    style_description: str


@dataclass(frozen=True, slots=True)
class DerivativeSheetSemantics:
    """衍生资产图的语义输入：只有相对本体的变化描述，画风由本体资产图承载。"""

    asset_type: str
    owner: str
    derivative: str
    description: str


@dataclass(frozen=True, slots=True)
class AssetViewSemantics:
    target: AssetViewTarget
    description: str


type GenerationSemantics = (
    AssetViewSemantics | StoryboardImageSemantics | AssetSheetSemantics | DerivativeSheetSemantics
)


@dataclass(frozen=True, slots=True)
class RenderedInput:
    """按完整参考图集渲染的提示词。``warnings`` 与任务结果的 ``{key, params}`` 同形。"""

    prompt: str
    references: tuple[VisualReference, ...] = ()
    warnings: tuple[dict[str, Any], ...] = ()


ClaimBinder = Callable[[Sequence[ArtifactInputClaim], Mapping[str, str]], Sequence[ArtifactInputClaim]]


class FrozenGenerationInput:
    """冻结后的生成输入：实发参考图、渲染好的提示词、登记依据与绑定后的 claims。

    作为上下文管理器使用，退出时清理任务私有的参考图快照。
    """

    __slots__ = ("basis", "claims", "prompt", "references", "warnings")

    def __init__(
        self,
        *,
        prompt: str,
        references: FrozenImageReferences,
        basis: ArtifactBasis,
        claims: tuple[ArtifactInputClaim, ...],
        warnings: tuple[dict[str, Any], ...],
    ) -> None:
        self.prompt = prompt
        self.references = references
        self.basis = basis
        self.claims = claims
        self.warnings = warnings

    def __enter__(self) -> FrozenGenerationInput:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.references.cleanup()


def _refusal(gaps: tuple[InputGap, ...]) -> InputRefused | None:
    return InputRefused(reasons=gaps) if gaps else None


@dataclass(frozen=True)
class ImageGenerationInput[S: GenerationSemantics]:
    """生成输入：语义、画布比例、按装配序排列的完整参考图集，以及全部缺口。

    有缺口时语义里缺的值留空、参考图集不含缺的那几张；它只能投影期望依据，不能渲染与冻结。
    """

    semantics: S
    canvas_ratio: str
    references: tuple[AssembledReference, ...]
    gaps: tuple[InputGap, ...] = ()

    @property
    def refusal(self) -> InputRefused | None:
        """生成被拒的全部缺口；输入成立时为 ``None``。"""

        return _refusal(self.gaps)

    def _references_for(self, maximum: int | None) -> tuple[AssembledReference, ...]:
        if isinstance(self.semantics, DerivativeSheetSemantics) and maximum == 1:
            return self.references[:1]
        return self.references

    def expected_basis(self, *, max_reference_images: int | None = None) -> ArtifactBasis:
        """按项目现状投影的期望依据，供目标态规划器判定时效；缺的项记为缺席。"""

        return _visual_basis(
            self.semantics,
            self.canvas_ratio,
            [reference.visual for reference in self._references_for(max_reference_images)],
            absent=self.gaps,
        )

    def visuals_for_request(
        self, maximum: int | None, extra_slots: Sequence[VisualReference] = ()
    ) -> tuple[VisualReference, ...]:
        visuals = tuple(ref.visual for ref in self._references_for(maximum))
        return append_reference_slots(visuals, extra_slots)

    def render(
        self, *, max_reference_images: int | None, model: str, extra_slots: Sequence[VisualReference] = ()
    ) -> RenderedInput:
        """校验上限后按装配序渲染预览，编号与 :meth:`freeze` 一致。"""

        self._require_complete()
        visuals = self.visuals_for_request(max_reference_images, extra_slots)
        require_reference_image_limit(visuals, max_reference_images, model=model)
        return RenderedInput(prompt=_render_prompt(self.semantics, visuals), references=visuals)

    def freeze(
        self,
        *,
        max_reference_images: int | None,
        model: str,
        bind_claims: ClaimBinder,
        extra_slots: Sequence[VisualReference] = (),
    ) -> FrozenGenerationInput:
        """校验上限，冻结完整参考图集，再绑定 claim、渲染提示词并构造登记依据。"""

        self._require_complete()
        return _freeze(
            self.semantics,
            self.canvas_ratio,
            self._references_for(max_reference_images),
            visuals=self.visuals_for_request(max_reference_images, extra_slots),
            max_reference_images=max_reference_images,
            model=model,
            bind_claims=bind_claims,
        )

    def _require_complete(self) -> None:
        if self.gaps:
            raise ValueError("generation input has gaps; it can only project an expected basis")


class StoryboardImageInput(ImageGenerationInput[StoryboardImageSemantics]):
    """一张普通分镜图成立的生成输入。"""


class AssetSheetInput(ImageGenerationInput[AssetSheetSemantics]):
    """一张资产图（角色、场景、道具、商品）成立的生成输入。"""


class DerivativeSheetInput(ImageGenerationInput[DerivativeSheetSemantics]):
    """一张衍生资产图成立的生成输入：主参考图是本体资产图，可选正脸特写。"""


def storyboard_image_input(
    project: Mapping[str, Any],
    script: dict[str, Any],
    *,
    resource_id: str,
    observation: InputObservation,
    item_index: int | None = None,
    catalog: ReferenceCatalog | None = None,
) -> StoryboardImageInput:
    """按项目现状为一张分镜图备齐生成输入。

    装配序：商品（每件先资产图、再原图；没有资产图的商品只用原图）→ 角色、场景、道具资产图
    （按字段序）→ 补充参考素材 → 连戏分镜图，按路径去重、保留首次出现。

    缺口：引用未登记；角色、场景、道具没有资产图或资产图不可用；商品声明了资产图但不可用；
    声明了原图但读不到；提示词待生成。商品既没有资产图也没有原图时
    只用文字，不算缺口。

    条目不存在或字段结构损坏抛 ``ValueError``。
    """

    items, id_field, char_field, scene_field, prop_field = get_storyboard_items(script)
    resolved = (
        find_storyboard_item(items, id_field, resource_id) if item_index is None else (items[item_index], item_index)
    )
    if resolved is None:
        raise ValueError(f"scene/segment not found: {resource_id}")
    item, _ = resolved

    style = project.get("style", "")
    style_description = project.get("style_description", "")
    if not isinstance(style, str) or not isinstance(style_description, str):
        raise ValueError("storyboard style and style description must be strings")
    canvas_ratio = resolve_video_aspect_ratio(project, "storyboards")

    if catalog is None:
        catalog = build_reference_catalog(project)
    assembly = _Assembly(observation)
    image_prompt = item.get("image_prompt")
    if image_prompt is None:
        assembly.gap(InputGap(PROMPT_PENDING_CODE, name=resource_id))

    for name in _reference_names(item, "products_in_shot"):
        assembly.add_product(catalog, name)
    assembly.add_storyboard_references(catalog, item, char_field, scene_field, prop_field)
    if item.get("shot_reference") is not None:
        assembly.add_shot(ShotReferences(project, observation.project_dir, script), item["shot_reference"])
    return StoryboardImageInput(
        semantics=StoryboardImageSemantics(
            resource_id=resource_id,
            image_prompt=image_prompt,
            style=style,
            style_description=style_description,
            asset_names=project_basis_records_asset_names(project),
        ),
        canvas_ratio=canvas_ratio,
        references=tuple(assembly.references),
        gaps=tuple(assembly.gaps),
    )


@dataclass(frozen=True, slots=True)
class GridReferences:
    """一张宫格的参考图集与缺口。宫格的合成依据由宫格执行器按冻结后的参考图构造。"""

    references: tuple[AssembledReference, ...]
    gaps: tuple[InputGap, ...] = ()

    @property
    def refusal(self) -> InputRefused | None:
        """生成被拒的全部缺口；参考图集成立时为 ``None``。"""

        return _refusal(self.gaps)


def grid_references(
    project: Mapping[str, Any],
    script: dict[str, Any],
    *,
    member_ids: Sequence[str],
    observation: InputObservation,
) -> GridReferences:
    """按项目现状为一张宫格备齐参考图集。

    装配序：按 ``member_ids`` 的顺序，逐个成员分镜取角色、场景、道具资产图（按字段序），
    取并集并按路径去重、保留首次出现；不含商品。

    缺口：引用未登记；角色、场景、道具没有资产图或资产图不可用。

    成员不存在或字段结构损坏抛 ``ValueError``。
    """

    items, id_field, char_field, scene_field, prop_field = get_storyboard_items(script)
    catalog = build_reference_catalog(project)
    assembly = _Assembly(observation)
    for member_id in member_ids:
        resolved = find_storyboard_item(items, id_field, member_id)
        if resolved is None:
            raise ValueError(f"scene/segment not found: {member_id}")
        item, _index = resolved
        assembly.add_storyboard_references(catalog, item, char_field, scene_field, prop_field)
    return GridReferences(references=tuple(assembly.references), gaps=tuple(assembly.gaps))


def asset_sheet_input(
    project: Mapping[str, Any],
    *,
    asset_type: str,
    name: str,
    observation: InputObservation,
) -> AssetSheetInput:
    """按项目现状为一张资产图备齐生成输入。

    描述只取项目里存储的条目。参考图是作者上传的原图：角色 0 到 1 张，商品全部，场景和道具
    没有；原图不是登记产物，没有 claim。

    缺口：描述为空；声明了原图但读不到。

    资产不存在或字段结构损坏抛 ``ValueError``。
    """

    spec = ASSET_SPECS[asset_type]
    asset_name, asset = _asset_entry(project.get(spec.bucket_key), name, label=asset_type)
    style = project.get("style", "")
    style_description = project.get("style_description", "")
    if not isinstance(style, str) or not isinstance(style_description, str):
        raise ValueError("asset sheet style and style description must be strings")

    assembly = _Assembly(observation)
    description = _stored_description(asset)
    if not description:
        assembly.gap(InputGap(ASSET_DESCRIPTION_REQUIRED_CODE, asset_type, asset_name))
    for original in _asset_originals(asset, spec):
        assembly.add_original(asset_type, asset_name, original)

    return AssetSheetInput(
        semantics=AssetSheetSemantics(
            asset_type=asset_type,
            name=asset_name,
            description=description,
            style=style,
            style_description=style_description,
        ),
        canvas_ratio=spec.primary_canvas_ratio,
        references=tuple(assembly.references),
        gaps=tuple(assembly.gaps),
    )


class AssetViewInput(ImageGenerationInput[AssetViewSemantics]):
    """An angle conditioned on the selected look's primary sheet."""


def asset_view_input(
    project: Mapping[str, Any], *, target: AssetViewTarget, observation: InputObservation
) -> AssetViewInput:
    spec = ASSET_SPECS[target.asset_type]
    entry = target.entry(project)
    assembly = _Assembly(observation)
    assembly.add_owner_sheet(spec, target.subject_id, entry)
    return AssetViewInput(
        semantics=AssetViewSemantics(target, _stored_description(entry)),
        canvas_ratio=spec.primary_canvas_ratio,
        references=tuple(assembly.references),
        gaps=tuple(assembly.gaps),
    )


def derivative_sheet_input(
    project: Mapping[str, Any],
    *,
    asset_type: str,
    owner: str,
    derivative: str,
    observation: InputObservation,
) -> DerivativeSheetInput:
    """按项目现状为一张衍生资产图备齐生成输入。

    基础造型的设定图是主参考图，可用性与分镜图引用的设定图同一判定。

    缺口：衍生缺变化描述；本体资产图未声明或不可用。

    本体或衍生不存在、字段结构损坏抛 ``ValueError``。
    """

    spec = ASSET_SPECS[asset_type]
    owner_name, owner_asset = _asset_entry(project.get(spec.bucket_key), owner, label=asset_type)
    derivative_name, derivative_asset = _asset_entry(
        owner_asset.get(DERIVATIVES_FIELD), derivative, label=f"derivative of {owner_name}"
    )

    assembly = _Assembly(observation)
    description = _stored_description(derivative_asset)
    if not description:
        assembly.gap(InputGap(DERIVATIVE_DESCRIPTION_REQUIRED_CODE, asset_type, derivative_name))
    assembly.add_owner_sheet(spec, owner_name, owner_asset)
    if "closeup" in spec.view_slots and assembly.references:
        assembly.add_closeup(asset_type, owner_name, owner_asset)

    return DerivativeSheetInput(
        semantics=DerivativeSheetSemantics(
            asset_type=asset_type, owner=owner_name, derivative=derivative_name, description=description
        ),
        canvas_ratio=spec.primary_canvas_ratio,
        references=tuple(assembly.references),
        gaps=tuple(assembly.gaps),
    )


def _asset_entry(bucket: object, name: str, *, label: str) -> tuple[str, Mapping[str, Any]]:
    """按资产身份（去两端空白、NFC）在资产表里取条目，返回身份名与条目。

    与目标态规划器登记资产图的身份同一坐标：存量里两端带空白的键也按去空白后的名字寻址。
    同一身份的多个键后写入的胜出。不存在或条目不是对象抛 ``ValueError``。
    """

    identity = asset_name_comparison_key(name)
    found: object = None
    if isinstance(bucket, Mapping):
        for key, entry in bucket.items():
            if isinstance(key, str) and asset_name_comparison_key(key) == identity:
                found = entry
    if not identity or not isinstance(found, Mapping):
        raise ValueError(f"{label} not found: {name}")
    return identity, found


def _stored_description(asset: Mapping[str, Any]) -> str:
    """条目里存储的描述，去两端空白；未填写返回空串，类型不对抛 ``ValueError``。"""

    description = asset.get("description")
    if description is None:
        return ""
    if not isinstance(description, str):
        raise ValueError("asset description must be a string")
    return description.strip()


def _asset_originals(asset: Mapping[str, Any], spec: AssetSpec) -> list[str]:
    """资产登记的原图路径，按字段声明序；列表字段按 schema 取列表，其余取单值。"""

    paths: list[str] = []
    for field in spec.original_image_fields:
        if field in spec.extra_list_fields:
            paths.extend(_declared_originals(asset, field))
        elif (path := _declared_path(asset, field)) is not None:
            paths.append(path)
    return paths


def _reference_names(item: Mapping[str, Any], field: str | None) -> list[str]:
    if field is None:
        return []
    values = item.get(field)
    if values is None:
        return []
    if not isinstance(values, list | tuple) or any(not isinstance(value, str) for value in values):
        raise ValueError(f"storyboard reference field {field} must be a list of names")
    return [value for value in values if value]


class _Assembly:
    """一次装配的累加器：参考图按路径去重，缺口按内容去重，两者都保序。"""

    def __init__(self, observation: InputObservation) -> None:
        self._observation = observation
        self.references: list[AssembledReference] = []
        self.gaps: list[InputGap] = []
        self._seen_paths: set[str] = set()

    def gap(self, gap: InputGap) -> None:
        if gap not in self.gaps:
            self.gaps.append(gap)

    def _append(self, reference: AssembledReference) -> None:
        if reference.artifact_path in self._seen_paths:
            return
        self._seen_paths.add(reference.artifact_path)
        self.references.append(reference)

    def _available(self, key: ArtifactKey, declared_path: str) -> tuple[ObservedFile, ArtifactInputClaim] | None:
        """「可用」的唯一判定：清单登记在该路径且文件在场；成立时同时产出候选 claim。"""

        entry = self._observation.registered(key)
        if entry is None:
            return None
        observed = self._observation.observe(declared_path)
        if observed is None or observed.artifact_path != entry.artifact_path:
            return None
        return observed, ArtifactInputClaim(key=key, artifact_path=observed.artifact_path)

    def add_storyboard_references(
        self,
        catalog: ReferenceCatalog,
        item: Mapping[str, Any],
        char_field: str | None,
        scene_field: str,
        prop_field: str,
    ) -> None:
        views = normalize_reference_views(item.get("reference_views"))
        for asset_type, field in (("character", char_field), ("scene", scene_field), ("prop", prop_field)):
            for name in _reference_names(item, field):
                slots = views.get(asset_name_comparison_key(name), []) if asset_type == "character" else ()
                self.add_sheet(catalog, asset_type, name, slots)
        self.add_composition(item)

    def _subject_image(self, key: ArtifactKey, path: str, slot: str) -> SubjectReferenceImage | None:
        if available := self._available(key, path):
            observed, _ = available
            return SubjectReferenceImage(
                slot,
                observed.path,
                observed.artifact_path,
                key,
                "sheet" if slot == PRIMARY_VIEW_SLOT else f"view:{slot}",
                observed.content_digest,
            )
        return None

    def add_sheet(self, catalog: ReferenceCatalog, asset_type: str, name: str, slots: Sequence[str] = ()) -> None:
        entry = catalog.lookup(asset_type, name)
        if entry is None:
            self.gap(InputGap(UNREGISTERED_REFERENCE_CODE, asset_type, name))
            return
        name = entry.name
        sheet = _declared_path(entry.asset, entry.spec.sheet_field)
        if not sheet:
            self.gap(InputGap(SHEET_MISSING_CODE, asset_type, name))
            return
        views = entry.asset.get(VIEWS_FIELD) if isinstance(entry.asset, Mapping) else None
        group = subject_references(asset_type, name, sheet, views, slots, self._subject_image)
        if not group.images:
            self.gap(InputGap(SHEET_MISSING_CODE, asset_type, name))
        for image in group.images:
            assert image.artifact_path
            assert image.artifact_key
            self._append(
                AssembledReference(
                    visual=VisualReference(
                        path=image.path,
                        role="asset_sheet",
                        logical_type=asset_type,
                        logical_id=name,
                        kind=image.kind,
                        content_digest=image.content_digest,
                    ),
                    artifact_path=image.artifact_path,
                    claim=ArtifactInputClaim(key=image.artifact_key, artifact_path=image.artifact_path),
                )
            )

    def add_product(self, catalog: ReferenceCatalog, name: str) -> None:
        entry = catalog.lookup("product", name)
        if entry is None:
            self.gap(InputGap(UNREGISTERED_REFERENCE_CODE, "product", name))
            return
        name = entry.name
        sheet = _declared_path(entry.asset, entry.spec.sheet_field)
        if sheet is not None:
            available = self._available(ArtifactKey.asset_sheet("product", entry.name), sheet)
            if available is None:
                self.gap(InputGap(SHEET_MISSING_CODE, "product", name))
            else:
                observed, claim = available
                self._append(
                    AssembledReference(
                        visual=_visual(
                            observed, role="asset_sheet", logical_type="product", logical_id=name, kind="sheet"
                        ),
                        artifact_path=observed.artifact_path,
                        claim=claim,
                    )
                )
        for original in _declared_originals(entry.asset, "reference_images"):
            self.add_original("product", name, original)

    def add_shot(self, shots: ShotReferences, raw: object) -> None:
        try:
            target = ShotReference.model_validate(raw)
            row = shots.resolve(target)
        except ShotReferenceError as exc:
            self.gap(InputGap(exc.code, name=exc.shot_id))
            return
        except ValueError:
            self.gap(InputGap("shot_reference_missing"))
            return
        path = get_generated_assets(row).get("storyboard_image")
        key = ArtifactKey.episode_storyboard(target.episode, target.shot_id)
        available = self._available(key, path) if path else None
        if available is None:
            self.gap(InputGap("shot_reference_image_missing", name=target.shot_id))
            return
        observed, claim = available
        self._append(
            AssembledReference(
                visual=_visual(observed, role="continuity", logical_type="storyboard", logical_id=target.shot_id),
                artifact_path=observed.artifact_path,
                claim=claim,
            )
        )

    def add_composition(self, item: Mapping[str, Any]) -> None:
        from lib.material.materials import get_project_material

        for material_id in item.get("extra_reference_materials") or ():
            try:
                material = get_project_material(self._observation.project_dir, material_id)
            except FileNotFoundError as exc:
                raise ValueError("missing composition reference") from exc
            if material.media_type != "image":
                raise ValueError("expected composition reference image")
            self.add_original("material", material_id, material.relative_path)

    def add_original(self, asset_type: str, name: str, original: str) -> None:
        """资产图的一张原图：声明了却读不到即缺口。"""

        observed = self._observation.observe(original)
        if observed is None:
            self.gap(InputGap(ORIGINAL_MISSING_CODE, asset_type, name))
            return
        self._append(
            AssembledReference(
                visual=_visual(observed, role="source", logical_type=asset_type, logical_id=name, kind="original"),
                artifact_path=observed.artifact_path,
            )
        )

    def add_closeup(self, asset_type: str, owner: str, entry: Mapping[str, Any]) -> None:
        path = _declared_path(entry.get(VIEWS_FIELD), "closeup")
        if path and (available := self._available(ArtifactKey.asset_view(asset_type, owner, "closeup"), path)):
            observed, claim = available
            self._append(
                AssembledReference(
                    visual=_visual(
                        observed, role="face_anchor", logical_type=asset_type, logical_id=owner, kind="closeup"
                    ),
                    artifact_path=observed.artifact_path,
                    claim=claim,
                )
            )

    def add_owner_sheet(self, spec: AssetSpec, owner: str, asset: Mapping[str, Any]) -> None:
        """衍生资产图的来源：本体资产图未声明或不可用即缺口。"""

        sheet = _declared_path(asset, spec.sheet_field)
        available = self._available(ArtifactKey.asset_sheet(spec.asset_type, owner), sheet) if sheet else None
        if available is None:
            self.gap(InputGap(DERIVATIVE_OWNER_SHEET_MISSING_CODE, spec.asset_type, owner))
            return
        observed, claim = available
        self._append(
            AssembledReference(
                visual=_visual(
                    observed,
                    role=DERIVATIVE_SOURCE_ROLE,
                    logical_type=spec.asset_type,
                    logical_id=owner,
                    kind=DERIVATIVE_SOURCE_KIND,
                ),
                artifact_path=observed.artifact_path,
                claim=claim,
            )
        )


def _declared_path(container: object, field: str) -> str | None:
    """条目里声明的路径；未声明（缺字段、``None``、空串）返回 ``None``，类型不对抛 ``ValueError``。"""

    if not isinstance(container, Mapping):
        return None
    value = container.get(field)
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a project-relative path")
    return value


def _declared_originals(container: object, field: str) -> list[str]:
    if not isinstance(container, Mapping):
        return []
    values = container.get(field)
    if values is None:
        return []
    if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
        raise ValueError(f"{field} must be a list of project-relative paths")
    return [value for value in values if value]


def _visual(
    observed: ObservedFile,
    *,
    role: str,
    logical_type: str,
    logical_id: str,
    kind: str | None = None,
) -> VisualReference:
    return VisualReference(
        path=observed.path,
        role=role,
        logical_type=logical_type,
        logical_id=logical_id,
        kind=kind,
        content_digest=observed.content_digest,
    )


def _visual_basis(
    semantics: GenerationSemantics,
    canvas_ratio: str,
    references: Sequence[VisualReference],
    *,
    absent: Sequence[InputGap] = (),
) -> ArtifactBasis:
    """期望依据与登记依据共用的构造器，按语义类型分派到对应的视觉依据构造器。

    ``absent`` 只来自期望依据：登记依据出自冻结，冻结只接受没有缺口的生成输入。
    """

    match semantics:
        case StoryboardImageSemantics():
            return build_storyboard_image_visual_basis(
                resource_id=semantics.resource_id,
                image_prompt=semantics.image_prompt,
                style=semantics.style,
                style_description=semantics.style_description,
                aspect_ratio=canvas_ratio,
                references=references,
                absent=absent,
                asset_names=semantics.asset_names,
            )
        case AssetSheetSemantics():
            return build_asset_sheet_visual_basis(
                asset_type=semantics.asset_type,
                asset_id=semantics.name,
                description=semantics.description,
                style=semantics.style,
                style_description=semantics.style_description,
                aspect_ratio=canvas_ratio,
                references=references,
                absent=absent,
            )
        case AssetViewSemantics():
            return build_asset_view_basis(
                semantics.target, semantics.description, references[0] if references else None
            )
        case DerivativeSheetSemantics():
            if len(references) > 2:
                raise ValueError("Too many derivative references")
            return build_derivative_sheet_basis(
                asset_type=semantics.asset_type,
                owner_name=semantics.owner,
                derivative_name=semantics.derivative,
                description=semantics.description,
                aspect_ratio=canvas_ratio,
                source=references[0] if references else None,
                closeup=references[1] if len(references) > 1 else None,
                absent=absent,
            )


_ASSET_SHEET_PROMPT_BUILDERS: dict[str, Callable[[str, str, str, str], str]] = {
    "character": build_character_prompt,
    "scene": build_scene_prompt,
    "prop": build_prop_prompt,
    "product": build_product_prompt,
}


def _render_prompt(semantics: GenerationSemantics, sent: Sequence[VisualReference]) -> str:
    match semantics:
        case StoryboardImageSemantics():
            return render_storyboard_image_prompt(
                semantics.image_prompt,
                style=semantics.style,
                style_description=semantics.style_description,
                references=sent,
            )
        case AssetSheetSemantics():
            builder = _ASSET_SHEET_PROMPT_BUILDERS[semantics.asset_type]
            return builder(semantics.name, semantics.description, semantics.style, semantics.style_description)
        case DerivativeSheetSemantics():
            prompt = build_derivative_prompt(semantics.asset_type, semantics.description)
            return prompt + "\n第二张图仅用于核对面部特征，构图以第一张图为准。" if len(sent) > 1 else prompt
        case AssetViewSemantics():
            target = semantics.target
            return build_asset_view_prompt(
                target.asset_type, target.view_slot, target.subject_id, semantics.description
            )


def append_reference_slots(
    visuals: Sequence[VisualReference], extra_slots: Sequence[VisualReference]
) -> tuple[VisualReference, ...]:
    """按原始路径去重，临时参考图始终排在脚本声明的参考图之后。"""
    seen = {ref.path for ref in visuals}
    ordered = list(visuals)
    for ref in extra_slots:
        if ref.path not in seen:
            ordered.append(ref)
            seen.add(ref.path)
    return tuple(ordered)


def _freeze(
    semantics: GenerationSemantics,
    canvas_ratio: str,
    references: Sequence[AssembledReference],
    *,
    visuals: Sequence[VisualReference],
    max_reference_images: int | None,
    model: str,
    bind_claims: ClaimBinder,
) -> FrozenGenerationInput:
    require_reference_image_limit(visuals, max_reference_images, model=model)
    frozen = freeze_image_references(
        [{"image": visual.path} for visual in visuals] or None,
        visuals,
        model=model,
    )
    try:
        # 临时参考参与实发和编号，只有脚本持久化的输入参与时效判定与 claim 绑定。
        persistent = frozen.visual_references[: len(references)]
        content_digests: dict[str, str] = {}
        for reference, frozen_visual in zip(references, persistent, strict=True):
            if frozen_visual.content_digest is None:
                raise ValueError("frozen visual reference has no content digest")
            content_digests[reference.artifact_path] = frozen_visual.content_digest
        claims = tuple(
            bind_claims([reference.claim for reference in references if reference.claim is not None], content_digests)
        )
        basis = _visual_basis(semantics, canvas_ratio, persistent)
        prompt = _render_prompt(semantics, frozen.visual_references)
    except BaseException:
        frozen.cleanup()
        raise
    return FrozenGenerationInput(
        prompt=prompt,
        references=frozen,
        basis=basis,
        claims=claims,
        warnings=(),
    )


__all__ = [
    "ASSET_DESCRIPTION_REQUIRED_CODE",
    "DERIVATIVE_DESCRIPTION_REQUIRED_CODE",
    "DERIVATIVE_OWNER_SHEET_MISSING_CODE",
    "ORIGINAL_MISSING_CODE",
    "PROMPT_PENDING_CODE",
    "AssembledReference",
    "AssetSheetInput",
    "AssetSheetSemantics",
    "AssetViewInput",
    "ClaimBinder",
    "DerivativeSheetInput",
    "DerivativeSheetSemantics",
    "FrozenGenerationInput",
    "GenerationSemantics",
    "GridReferences",
    "ImageGenerationInput",
    "InputGap",
    "InputObservation",
    "InputRefused",
    "ManifestInputObservation",
    "ObservedFile",
    "RenderedInput",
    "StoryboardImageInput",
    "StoryboardImageSemantics",
    "append_reference_slots",
    "asset_sheet_input",
    "asset_view_input",
    "derivative_sheet_input",
    "grid_references",
    "project_input_observation",
    "storyboard_image_input",
]
