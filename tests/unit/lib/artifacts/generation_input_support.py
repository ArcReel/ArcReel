from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from PIL import Image

from lib.artifacts.artifact_manifest import (
    ArtifactBasis,
    ArtifactInputClaim,
    ArtifactKey,
    ArtifactManifestEntry,
    InMemoryArtifactManifestAdapter,
)
from lib.artifacts.generation_input import ManifestInputObservation

_REGISTERED_BASIS = ArtifactBasis.build("test/registered", kind_version=1, inputs={}).digest


class GenerationImages:
    def __init__(self, root: Path, sheets: Mapping[ArtifactKey, str], originals: Sequence[str]) -> None:
        self.root = root
        self.registered = dict(sheets)
        self.files: set[str] = set()
        for index, relative in enumerate([*sheets.values(), *originals]):
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (2, 2), (index * 20 % 256, 64, 128)).save(target, format="PNG")
            self.files.add(relative)

    def remove_file(self, relative: str) -> None:
        (self.root / relative).unlink()
        self.files.remove(relative)

    def observation(self) -> ManifestInputObservation:
        adapter = InMemoryArtifactManifestAdapter(artifacts=set(self.files))
        for key, path in self.registered.items():
            adapter.put_entry(key, ArtifactManifestEntry(artifact_path=path, basis_digest=_REGISTERED_BASIS))
        return ManifestInputObservation(self.root, adapter)


def bind_claims(
    claims: Sequence[ArtifactInputClaim], content_digests: Mapping[str, str]
) -> tuple[ArtifactInputClaim, ...]:
    return tuple(replace(claim, content_digest=content_digests[claim.artifact_path]) for claim in claims)
