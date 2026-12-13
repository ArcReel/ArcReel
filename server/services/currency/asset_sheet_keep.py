"""沿用旧图只认可新描述。风格、原图、基础造型等依据始终从选中版本取（ADR 0012）。"""

import hashlib
import json
from dataclasses import dataclass

from lib.artifacts.artifact_currency import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import ArtifactBasis, ArtifactKey
from lib.artifacts.artifact_version_provenance import parse_image_version_basis
from lib.artifacts.generation_input import ASSET_DESCRIPTION_REQUIRED_CODE, DERIVATIVE_DESCRIPTION_REQUIRED_CODE
from lib.artifacts.visual_artifact_provenance import UPLOADED_ASSET_SHEET_BASIS_KIND


@dataclass(frozen=True, slots=True)
class DescriptionChange:
    token: str
    basis_digest: str
    description: str
    snapshot: str


def description_change(
    resolver: ArtifactCurrencyResolver, key: ArtifactKey, resource_type: str, name: str
) -> DescriptionChange | None:
    current = resolver.resolve_basis(key)
    if current is None or current.kind == UPLOADED_ASSET_SHEET_BASIS_KIND:
        return None
    record = resolver.selected_sheet(resource_type, name)
    if not record or not record.get("file"):
        return None
    try:
        frozen = parse_image_version_basis(resource_type, name, record)
    except ValueError:
        # 旧版若只留有整份摘要，无法证明究竟是哪项输入改过。
        return None

    inputs = frozen.to_evidence_dict()["inputs"]
    latest = current.to_evidence_dict()["inputs"]
    assert isinstance(inputs, dict)
    assert isinstance(latest, dict)
    if not isinstance(inputs["asset"].get("description"), str):
        return None
    description = latest["asset"]["description"]
    inputs["asset"]["description"] = description
    if not description:
        inputs["absent"] = [
            gap
            for gap in latest.get("absent", ())
            if gap["code"] in {ASSET_DESCRIPTION_REQUIRED_CODE, DERIVATIVE_DESCRIPTION_REQUIRED_CODE}
        ]
    adjusted = ArtifactBasis(frozen.kind, kind_version=frozen.kind_version, inputs=inputs)
    entry = resolver.manifest_snapshot.entries[key]
    if adjusted.digest == entry.basis_digest:
        return None
    evidence = [
        key.encode(),
        entry.artifact_path,
        entry.basis_digest,
        adjusted.digest,
        record["version"],
        record["file"],
        resolver.artifact_content_digest(entry.artifact_path),
    ]
    token = hashlib.sha256(json.dumps(evidence).encode()).hexdigest()
    return DescriptionChange(token, adjusted.digest, description, record["file"])
