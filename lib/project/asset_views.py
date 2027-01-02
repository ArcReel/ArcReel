"""One independently versioned angle of a base or derivative asset sheet."""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from lib.artifacts.manifest_types import ArtifactBasis, ArtifactKey
from lib.artifacts.visual_artifact_provenance import VisualReference
from lib.project.asset_derivatives import derivative_resource_type
from lib.project.asset_types import ASSET_SPECS, DERIVATIVES_FIELD, resolve_asset_key, validate_asset_name
from lib.project.resource_paths import resource_relative_path

VIEW_TASK_TYPES = frozenset({"character_view", "character_view_pack"})
VIEWS_FIELD = "views"
VIEW_RESOURCE_TYPES = {f"{kind}_views": kind for kind, spec in ASSET_SPECS.items() if spec.view_slots}


@dataclass(frozen=True, slots=True)
class AssetViewTarget:
    asset_type: str
    owner_key: str
    derivative_key: str | None
    view_slot: str

    def __post_init__(self) -> None:
        if self.asset_type not in ASSET_SPECS or self.view_slot not in ASSET_SPECS[self.asset_type].view_slots:
            raise ValueError("Invalid asset view slot")
        object.__setattr__(self, "owner_key", validate_asset_name(self.owner_key))
        if self.derivative_key is not None:
            object.__setattr__(self, "derivative_key", validate_asset_name(self.derivative_key))

    @property
    def subject_id(self) -> str:
        return self.owner_key if self.derivative_key is None else f"{self.owner_key}/{self.derivative_key}"

    @property
    def primary_resource(self) -> tuple[str, str]:
        resource = (
            derivative_resource_type(self.asset_type)
            if self.derivative_key
            else ASSET_SPECS[self.asset_type].bucket_key
        )
        return resource, self.subject_id

    @property
    def artifact_key(self) -> ArtifactKey:
        return ArtifactKey.asset_view(self.asset_type, self.subject_id, self.view_slot)

    @property
    def resource_type(self) -> str:
        return f"{self.asset_type}_views"

    @property
    def resource_id(self) -> str:
        look = "base" if self.derivative_key is None else f"look-{self.derivative_key}"
        return f"{self.owner_key}/{look}/{self.view_slot}"

    @property
    def path(self) -> str:
        return resource_relative_path(self.resource_type, self.resource_id)

    @classmethod
    def from_resource(cls, resource_type: str, resource_id: str) -> AssetViewTarget:
        owner, look, slot = resource_id.split("/")
        if look != "base" and not look.startswith("look-"):
            raise ValueError("Invalid view identity")
        return cls(VIEW_RESOURCE_TYPES[resource_type], owner, None if look == "base" else look[5:], slot)

    @classmethod
    def from_subject(cls, asset_type: str, subject_id: str, slot: str) -> AssetViewTarget:
        owner, sep, look = subject_id.partition("/")
        return cls(asset_type, owner, look if sep else None, slot)

    def select(self, project: dict[str, Any]) -> None:
        self.entry(project).setdefault(VIEWS_FIELD, {})[self.view_slot] = self.path

    def entry(self, project: Mapping[str, Any]) -> dict[str, Any]:
        bucket = project.get(ASSET_SPECS[self.asset_type].bucket_key, {})
        owner = resolve_asset_key(bucket, self.owner_key)
        if owner is None:
            raise KeyError(self.owner_key)
        entry = bucket[owner]
        if self.derivative_key is not None:
            table = entry.get(DERIVATIVES_FIELD, {})
            key = resolve_asset_key(table, self.derivative_key)
            if key is None:
                raise KeyError(self.derivative_key)
            entry = table[key]
        return entry


def view_targets(asset_type: str, owner: str, derivative: str | None = None) -> Iterator[AssetViewTarget]:
    for slot in ASSET_SPECS[asset_type].view_slots:
        yield AssetViewTarget(asset_type, owner, derivative, slot)


def build_asset_view_basis(target: AssetViewTarget, description: str, source: VisualReference | None) -> ArtifactBasis:
    # Names and paths can change during a rename. The source pixels identify the look.
    return ArtifactBasis.build(
        "artifact-visual/asset-view",
        kind_version=1,
        inputs={
            "type": target.asset_type,
            "slot": target.view_slot,
            "description": description,
            "source": source.evidence()["sha256"] if source else None,
            "aspect_ratio": ASSET_SPECS[target.asset_type].primary_canvas_ratio,
        },
    )
