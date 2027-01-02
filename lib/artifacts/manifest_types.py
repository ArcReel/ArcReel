"""Project artifact manifest core types, keys, basis descriptors, and JSON payload codec."""

import base64
import hashlib
import json
import math
import os
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from functools import lru_cache
from pathlib import PurePosixPath, PureWindowsPath
from typing import NamedTuple, Protocol, Self, cast

from lib.infra.content_digest import (
    CONTENT_DIGEST_RE,
    HASH_ALGORITHM,
    PREFIXED_DIGEST_RE,
    canonical_json_bytes,
    prefixed,
)
from lib.infra.schema_guards import is_str
from lib.project.asset_types import ASSET_SPECS, ASSET_TYPES, asset_name_comparison_key, validate_asset_name

_KEY_PREFIX = "artifact-key-v1:"
MANIFEST_FILENAME = ".arcreel_artifacts.json"
LOCK_FILENAME = ".artifact_manifest.lock"
MANIFEST_SCHEMA_VERSION = 1
ARCHIVE_MANIFEST_SCHEMA_VERSION = 2
LOCK_TIMEOUT_SECONDS = 10.0
_RESERVED_ARTIFACT_PATHS = frozenset({MANIFEST_FILENAME, LOCK_FILENAME})
_WINDOWS_RESERVED_ARTIFACT_PATHS = frozenset(path.casefold() for path in _RESERVED_ARTIFACT_PATHS)
O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


class ArtifactKind(StrEnum):
    """Kinds supported by the project artifact manifest schema."""

    ASSET_VIEW = "asset-view"
    ASSET_SHEET = "asset-sheet"
    EPISODE_SCRIPT_PLAN = "episode-script-plan"
    EPISODE_SCRIPT = "episode-script"
    EPISODE_GRID = "episode-grid"
    EPISODE_STORYBOARD = "episode-storyboard"
    EPISODE_VIDEO = "episode-video"
    EPISODE_AUDIO = "episode-audio"
    EPISODE_SUBTITLE = "episode-subtitle"
    EPISODE_PRESENTATION = "episode-presentation"
    EPISODE_FINAL_CUT = "episode-final-cut"
    EPISODE_JIANYING_DRAFT = "episode-jianying-draft"
    EPISODE_STORYBOARD_EXPORT = "episode-storyboard-export"
    PROJECT_BGM = "project-bgm"


class StoryboardFormat(StrEnum):
    IMAGES = "images"
    PDF = "pdf"
    ANIMATIC = "animatic"


TIMELINE_ARTIFACT_KINDS = frozenset(
    {ArtifactKind.EPISODE_FINAL_CUT, ArtifactKind.EPISODE_JIANYING_DRAFT, ArtifactKind.EPISODE_STORYBOARD_EXPORT}
)


PROJECT_LEVEL_ARTIFACT_KINDS = frozenset({ArtifactKind.ASSET_SHEET, ArtifactKind.ASSET_VIEW, ArtifactKind.PROJECT_BGM})
"""不属于任何一集的产物种类。"""

NARRATION_VERSIONS = frozenset({"without_narration", "with_narration"})
"""成片与剪映草稿的旁白版本：带旁白只对 TTS 项目开放。"""

FINAL_CUT_SUBTITLE_MODES = frozenset({"no_subtitles", "burned_subtitles"})
"""成片是否烧入字幕。"""

_EDIT_TIMELINE_ID_RE = re.compile(r"^tl-[0-9a-f]{8}$")
_BGM_ID_RE = re.compile(r"^bgm-[0-9a-f]{8}$")


class ArtifactStatus(StrEnum):
    """Currency of a formal artifact relative to its current direct-input basis."""

    CURRENT = "current"
    STALE = "stale"
    MISSING = "missing"
    BLOCKED = "blocked"


class ArtifactManifestError(RuntimeError):
    """Manifest storage cannot be read or safely updated."""


class RuntimeFileReplacedError(ArtifactManifestError):
    """A runtime file was replaced or removed between its identity check and open."""


class ArtifactRegistrationError(ArtifactManifestError):
    """A basis cannot be registered before its formal artifact is safely present."""


@dataclass(frozen=True, slots=True)
class ArtifactBlocker:
    code: str
    path: str
    detail: str


@dataclass(frozen=True, slots=True)
class ArtifactComparison:
    status: ArtifactStatus
    artifact_path: str
    blocker: ArtifactBlocker | None = None

    @property
    def usable(self) -> bool:
        return self.status in {ArtifactStatus.CURRENT, ArtifactStatus.STALE}


CONTENT_FACT_ARTIFACT_KINDS = frozenset({ArtifactKind.EPISODE_VIDEO, ArtifactKind.EPISODE_AUDIO})
"""登记时记下正式文件自身内容事实的产物种类。"""


@dataclass(frozen=True, slots=True)
class ArtifactContentFacts:
    """登记那一刻正式文件自身的内容事实：裸 sha256 hexdigest、字节数与纳秒 mtime。"""

    digest: str
    size: int
    mtime_ns: int

    def __post_init__(self) -> None:
        if not is_str(self.digest) or CONTENT_DIGEST_RE.fullmatch(self.digest) is None:
            raise ValueError("artifact content digest must be a lowercase SHA-256 digest")
        if type(self.size) is not int or self.size < 0 or type(self.mtime_ns) is not int:
            raise ValueError("artifact content size and mtime_ns must be integers")


@dataclass(frozen=True, slots=True)
class ArtifactManifestEntry:
    """一件正式产物的登记：身份由键给出，相等只看路径与生成依据摘要。

    ``content`` 是写入时记下的文件事实，可选（旧条目与无法证明一致的条目没有），
    不参与相等比较：时效比对、写入方 CAS、回滚判断都只认路径与依据。
    """

    artifact_path: str
    basis_digest: str
    content: ArtifactContentFacts | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class ArtifactInputClaim:
    """One Manifest-backed formal artifact selected as a provider input."""

    key: ArtifactKey
    artifact_path: str
    basis_digest: str | None = None
    content_digest: str | None = None


@dataclass(frozen=True, slots=True)
class ArtifactManifestSnapshot:
    """One complete Manifest version read without the lock, for one request's comparisons.

    ``file_stat`` is the stat of the Manifest file the entries were parsed from
    (``None`` when the project has no Manifest yet).  ``entries`` is shared and
    read-only.
    """

    entries: Mapping[ArtifactKey, ArtifactManifestEntry]
    file_stat: os.stat_result | None


@dataclass(frozen=True, slots=True)
class ArtifactManifestArchiveSnapshot:
    """Complete portable claims bound to the exported formal artifact bytes."""

    entries: Mapping[ArtifactKey, ArtifactManifestEntry]
    content_digests: Mapping[ArtifactKey, str]


@dataclass(frozen=True, slots=True)
class ArtifactObservation:
    artifact_path: str
    present: bool
    blocker: ArtifactBlocker | None = None
    content_digest: str | None = None
    content_bytes: bytes | None = None
    file_stat: os.stat_result | None = None
    """经受约束的描述符打开的那个文件版本的 stat；文件存在且可安全打开时给出，算了摘要时与摘要同属一个版本。"""


class ArtifactManifestAdapter(Protocol):
    """Storage seam used by the artifact manifest domain module."""

    def inspect_artifact(self, artifact_path: str) -> ArtifactObservation:
        raise NotImplementedError

    def inspect_artifact_content(self, artifact_path: str) -> ArtifactObservation:
        """Inspect like ``inspect_artifact`` and also hash the bytes when the storage holds them."""

        raise NotImplementedError

    def get_entry(self, key: ArtifactKey) -> ArtifactManifestEntry | None:
        raise NotImplementedError

    def snapshot_entries(self) -> Mapping[ArtifactKey, ArtifactManifestEntry]:
        """Return one decoded snapshot of the complete Manifest."""

        raise NotImplementedError

    def put_entry(self, key: ArtifactKey, entry: ArtifactManifestEntry) -> bool:
        raise NotImplementedError

    def delete_entry(self, key: ArtifactKey) -> bool:
        raise NotImplementedError

    def replace_entries_if_matches_atomically(
        self,
        *,
        expected: Mapping[ArtifactKey, ArtifactManifestEntry | None],
        replacements: Mapping[ArtifactKey, ArtifactManifestEntry | None],
    ) -> bool:
        """Compare-and-swap a scoped set of claims in one storage commit."""

        raise NotImplementedError

    def replace_snapshot_if_matches_atomically(
        self,
        *,
        expected: Mapping[ArtifactKey, ArtifactManifestEntry],
        replacement: Mapping[ArtifactKey, ArtifactManifestEntry],
    ) -> bool:
        """Replace a complete snapshot only when the complete current state matches."""

        raise NotImplementedError

    def replace_entries_atomically(
        self,
        entries: Mapping[ArtifactKey, ArtifactManifestEntry],
    ) -> bool:
        """Replace the complete manifest target state in one storage commit."""

        raise NotImplementedError


@dataclass(frozen=True, slots=True, init=False)
class ArtifactBasis:
    """Canonical, immutable evidence describing an artifact's direct inputs."""

    kind: str
    kind_version: int
    _normalized: bytes
    digest: str

    def __init__(self, kind: str, *, kind_version: int, inputs: Mapping[str, object]) -> None:
        if not kind:
            raise ValueError("basis kind must be a non-empty string")
        if type(kind_version) is not int or kind_version < 1:
            raise ValueError("basis kind_version must be a positive integer")
        normalized_inputs = _normalize_json(inputs)
        payload = {
            "inputs": normalized_inputs,
            "kind": kind,
            "kind_version": kind_version,
        }
        normalized = canonical_json_bytes(payload, allow_nan=False)
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "kind_version", kind_version)
        object.__setattr__(self, "_normalized", normalized)
        object.__setattr__(self, "digest", prefixed(hashlib.sha256(normalized).hexdigest()))

    @classmethod
    def build(cls, kind: str, *, kind_version: int, inputs: Mapping[str, object]) -> Self:
        return cls(kind, kind_version=kind_version, inputs=inputs)

    def normalized_bytes(self) -> bytes:
        return self._normalized

    def to_evidence_dict(self) -> dict[str, object]:
        """Return the complete canonical basis together with its verified digest."""

        payload = json.loads(self._normalized)
        return {**payload, "digest": self.digest}

    @classmethod
    def from_evidence_dict(cls, value: object) -> Self:
        """Parse complete portable evidence and verify its canonical digest."""

        if not isinstance(value, Mapping) or set(value) != {"kind", "kind_version", "inputs", "digest"}:
            raise ValueError("artifact basis evidence has an invalid schema")
        kind = value["kind"]
        kind_version = value["kind_version"]
        inputs = value["inputs"]
        digest = value["digest"]
        if not isinstance(kind, str) or not isinstance(inputs, Mapping):
            raise ValueError("artifact basis evidence has invalid canonical inputs")
        basis = cls(kind, kind_version=cast(int, kind_version), inputs=cast(Mapping[str, object], inputs))
        if not isinstance(digest, str) or basis.digest != digest:
            raise ValueError("artifact basis evidence digest does not match its canonical inputs")
        return basis


@dataclass(frozen=True, slots=True)
class ArtifactBasisDescriptor:
    """Strict, portable identity for a canonical basis used as source evidence."""

    kind: str
    kind_version: int
    digest: str

    def __post_init__(self) -> None:
        if not is_str(self.kind) or not self.kind:
            raise ValueError("artifact basis descriptor kind must be a non-empty string")
        if type(self.kind_version) is not int or self.kind_version < 1:
            raise ValueError("artifact basis descriptor kind_version must be a positive integer")
        if not is_str(self.digest) or PREFIXED_DIGEST_RE.fullmatch(self.digest) is None:
            raise ValueError("artifact basis descriptor digest must be a canonical sha256-v1 digest")

    @classmethod
    def from_basis(cls, basis: ArtifactBasis) -> Self:
        return cls(kind=basis.kind, kind_version=basis.kind_version, digest=basis.digest)

    @classmethod
    def from_dict(cls, value: object) -> Self:
        if not isinstance(value, Mapping):
            raise ValueError("artifact basis descriptor must be an object")
        if set(value) != {"kind", "kind_version", "digest"}:
            raise ValueError("artifact basis descriptor has an invalid schema")
        return cls(
            kind=cast(str, value["kind"]),
            kind_version=cast(int, value["kind_version"]),
            digest=cast(str, value["digest"]),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "kind_version": self.kind_version,
            "digest": self.digest,
        }


def compose_video_artifact_basis(
    *,
    visual: ArtifactBasis | ArtifactBasisDescriptor,
    speech: ArtifactBasis | ArtifactBasisDescriptor | None = None,
    duration: ArtifactBasis | ArtifactBasisDescriptor | None = None,
) -> ArtifactBasis:
    """Compose independently owned video inputs into one manifest basis.

    The resulting basis is registered under the existing episode-video key. A
    change in any present component consequently produces one stale comparison,
    rather than parallel visual/speech/duration artifact states.
    """

    visual_descriptor = _coerce_artifact_basis_descriptor(visual)
    speech_descriptor = _coerce_optional_artifact_basis_descriptor(speech)
    duration_descriptor = _coerce_optional_artifact_basis_descriptor(duration)
    return ArtifactBasis.build(
        "artifact-components/video",
        kind_version=1,
        inputs={
            "components": {
                "visual": visual_descriptor.to_dict(),
                "speech": speech_descriptor.to_dict() if speech_descriptor is not None else None,
                "duration": duration_descriptor.to_dict() if duration_descriptor is not None else None,
            }
        },
    )


def _coerce_artifact_basis_descriptor(
    value: ArtifactBasis | ArtifactBasisDescriptor,
) -> ArtifactBasisDescriptor:
    if isinstance(value, ArtifactBasis):
        return ArtifactBasisDescriptor.from_basis(value)
    return value


def _coerce_optional_artifact_basis_descriptor(
    value: ArtifactBasis | ArtifactBasisDescriptor | None,
) -> ArtifactBasisDescriptor | None:
    if value is None:
        return None
    return _coerce_artifact_basis_descriptor(value)


def encode_artifact_key_parts(kind: str, components: Sequence[object]) -> str:
    """Encode raw key parts into the manifest key wire form.

    Shared with :meth:`ArtifactKey.encode` so exactly one encoding exists, including
    for producers that cannot go through :class:`ArtifactKey` — a migration rewriting
    a key whose kind this build no longer defines has no typed key to encode.
    """

    payload = json.dumps([kind, *components], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    token = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    return _KEY_PREFIX + token


class ArtifactKeyParts(NamedTuple):
    """A manifest key's raw parts, before any :class:`ArtifactKind` is required to exist."""

    kind: str
    components: tuple[object, ...]


def decode_artifact_key_parts(value: str) -> ArtifactKeyParts | None:
    """Decode a manifest key back into its raw kind and components.

    Returns ``None`` for anything that is not this encoding.  Unlike
    :meth:`ArtifactKey.decode` the kind is not required to still be a supported
    :class:`ArtifactKind`, which is what lets a migration rewrite a renamed kind.
    """

    if not value.startswith(_KEY_PREFIX):
        return None
    token = value.removeprefix(_KEY_PREFIX)
    try:
        raw = base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
        payload = json.loads(raw.decode("utf-8"))
    except ValueError, RecursionError:
        return None
    if not isinstance(payload, list) or not payload or not isinstance(payload[0], str):
        return None
    return ArtifactKeyParts(payload[0], tuple(cast(list[object], payload)[1:]))


@dataclass(frozen=True, slots=True)
class ArtifactKey:
    """Typed artifact identity with a canonical reversible wire representation."""

    kind: ArtifactKind
    components: tuple[str | int, ...]

    def __post_init__(self) -> None:
        valid = False
        if self.kind is ArtifactKind.ASSET_SHEET and len(self.components) == 2:
            asset_type, asset_id = self.components
            if isinstance(asset_type, str) and asset_type in ASSET_TYPES and isinstance(asset_id, str):
                canonical_asset_id = asset_name_comparison_key(asset_id)
                if canonical_asset_id:
                    object.__setattr__(self, "components", (asset_type, canonical_asset_id))
                    valid = True
        elif self.kind is ArtifactKind.ASSET_VIEW and len(self.components) == 3:
            kind, subject, slot = self.components
            if (
                isinstance(kind, str)
                and kind in ASSET_SPECS
                and isinstance(subject, str)
                and isinstance(slot, str)
                and slot in ASSET_SPECS[kind].view_slots
            ):
                parts = subject.split("/")
                if len(parts) in (1, 2):
                    object.__setattr__(
                        self, "components", (kind, "/".join(validate_asset_name(part) for part in parts), slot)
                    )
                    valid = True
        elif self.kind in {ArtifactKind.EPISODE_SCRIPT_PLAN, ArtifactKind.EPISODE_SCRIPT} and len(self.components) == 1:
            episode = self.components[0]
            valid = type(episode) is int and episode > 0
        elif (
            self.kind
            in {
                ArtifactKind.EPISODE_GRID,
                ArtifactKind.EPISODE_STORYBOARD,
                ArtifactKind.EPISODE_VIDEO,
                ArtifactKind.EPISODE_AUDIO,
            }
            and len(self.components) == 2
        ):
            episode, resource_id = self.components
            valid = type(episode) is int and episode > 0 and isinstance(resource_id, str) and bool(resource_id)
        elif (
            self.kind in {ArtifactKind.EPISODE_SUBTITLE, ArtifactKind.EPISODE_PRESENTATION}
            and len(self.components) == 3
        ):
            episode, resource_id, variant = self.components
            valid = (
                type(episode) is int
                and episode > 0
                and isinstance(resource_id, str)
                and bool(resource_id)
                and isinstance(variant, str)
                and variant in {"post_production", "use_tts"}
            )
        elif self.kind is ArtifactKind.EPISODE_FINAL_CUT and len(self.components) == 4:
            episode, timeline_id, narration, subtitles = self.components
            valid = (
                type(episode) is int
                and episode > 0
                and isinstance(timeline_id, str)
                and _EDIT_TIMELINE_ID_RE.fullmatch(timeline_id) is not None
                and isinstance(narration, str)
                and narration in NARRATION_VERSIONS
                and isinstance(subtitles, str)
                and subtitles in FINAL_CUT_SUBTITLE_MODES
            )
        elif (
            self.kind in {ArtifactKind.EPISODE_JIANYING_DRAFT, ArtifactKind.EPISODE_STORYBOARD_EXPORT}
            and len(self.components) == 3
        ):
            episode, timeline_id, variant = self.components
            valid = (
                type(episode) is int
                and episode > 0
                and isinstance(timeline_id, str)
                and _EDIT_TIMELINE_ID_RE.fullmatch(timeline_id) is not None
                and isinstance(variant, str)
                and variant
                in (StoryboardFormat if self.kind is ArtifactKind.EPISODE_STORYBOARD_EXPORT else NARRATION_VERSIONS)
            )
        elif self.kind is ArtifactKind.PROJECT_BGM and len(self.components) == 1:
            bgm_id = self.components[0]
            valid = isinstance(bgm_id, str) and _BGM_ID_RE.fullmatch(bgm_id) is not None
        if not valid:
            raise ValueError(f"artifact key components do not match {self.kind!r}: {self.components!r}")

    @classmethod
    def asset_view(cls, asset_type: str, subject_id: str, view_slot: str) -> Self:
        return cls(ArtifactKind.ASSET_VIEW, (asset_type, subject_id, view_slot))

    @classmethod
    def asset_sheet(cls, asset_type: str, asset_id: str) -> Self:
        if asset_type not in ASSET_TYPES:
            raise ValueError(f"unsupported asset type: {asset_type!r}")
        return cls(ArtifactKind.ASSET_SHEET, (asset_type, _non_empty("asset_id", asset_id)))

    @classmethod
    def episode_script_plan(cls, episode: int) -> Self:
        return cls(ArtifactKind.EPISODE_SCRIPT_PLAN, (_episode_number(episode),))

    @classmethod
    def episode_script(cls, episode: int) -> Self:
        return cls(ArtifactKind.EPISODE_SCRIPT, (_episode_number(episode),))

    @classmethod
    def episode_grid(cls, episode: int, group_id: str) -> Self:
        return cls(ArtifactKind.EPISODE_GRID, (_episode_number(episode), _non_empty("group_id", group_id)))

    @classmethod
    def episode_storyboard(cls, episode: int, resource_id: str) -> Self:
        return cls(
            ArtifactKind.EPISODE_STORYBOARD,
            (_episode_number(episode), _non_empty("resource_id", resource_id)),
        )

    @classmethod
    def episode_video(cls, episode: int, resource_id: str) -> Self:
        return cls(
            ArtifactKind.EPISODE_VIDEO,
            (_episode_number(episode), _non_empty("resource_id", resource_id)),
        )

    @classmethod
    def episode_audio(cls, episode: int, resource_id: str) -> Self:
        """Identify one storyboard item or reference-video unit's narration audio."""

        return cls(
            ArtifactKind.EPISODE_AUDIO,
            (_episode_number(episode), _non_empty("resource_id", resource_id)),
        )

    @classmethod
    def episode_subtitle(cls, episode: int, resource_id: str, variant: str) -> Self:
        """Identify one rendition variant's mechanical subtitle artifact."""

        return cls(
            ArtifactKind.EPISODE_SUBTITLE,
            (
                _episode_number(episode),
                _non_empty("resource_id", resource_id),
                _rendition_variant(variant),
            ),
        )

    @classmethod
    def episode_presentation(cls, episode: int, resource_id: str, variant: str) -> Self:
        """Identify one independently current final-presentation variant."""

        return cls(
            ArtifactKind.EPISODE_PRESENTATION,
            (
                _episode_number(episode),
                _non_empty("resource_id", resource_id),
                _rendition_variant(variant),
            ),
        )

    @classmethod
    def episode_final_cut(cls, episode: int, timeline_id: str, narration: str, subtitles: str) -> Self:
        """Identify the final cut rendered from one edit timeline in one narration/subtitle variant."""

        return cls(ArtifactKind.EPISODE_FINAL_CUT, (_episode_number(episode), timeline_id, narration, subtitles))

    @classmethod
    def episode_jianying_draft(cls, episode: int, timeline_id: str, narration: str) -> Self:
        """Identify the Jianying draft exported from one edit timeline in one narration version."""

        return cls(ArtifactKind.EPISODE_JIANYING_DRAFT, (_episode_number(episode), timeline_id, narration))

    @classmethod
    def project_bgm(cls, bgm_id: str) -> Self:
        """Identify one uploaded project-level BGM; its basis is the uploaded bytes."""

        return cls(ArtifactKind.PROJECT_BGM, (bgm_id,))

    @classmethod
    def episode_resource_artifacts(cls, episode: int, resource_id: str) -> tuple[Self, ...]:
        """Enumerate every formal artifact identity owned by one script item."""

        return (
            cls.episode_storyboard(episode, resource_id),
            cls.episode_video(episode, resource_id),
            cls.episode_audio(episode, resource_id),
            cls.episode_subtitle(episode, resource_id, "post_production"),
            cls.episode_subtitle(episode, resource_id, "use_tts"),
            cls.episode_presentation(episode, resource_id, "post_production"),
            cls.episode_presentation(episode, resource_id, "use_tts"),
        )

    @property
    def episode_number(self) -> int | None:
        """Return the owning episode for any episode-scoped artifact key."""

        if self.kind in PROJECT_LEVEL_ARTIFACT_KINDS:
            return None
        episode = self.components[0]
        return episode if type(episode) is int else None

    def encode(self) -> str:
        return encode_artifact_key_parts(self.kind.value, self.components)

    @classmethod
    @lru_cache(maxsize=32768)
    def decode(cls, value: str) -> Self:
        if not value.startswith(_KEY_PREFIX):
            raise ValueError("artifact key has an unsupported encoding")
        parts = decode_artifact_key_parts(value)
        if parts is None:
            raise ValueError("artifact key is malformed")
        key = cls._from_parts(parts.kind, parts.components)
        if key.encode() != value:
            raise ValueError("artifact key is not canonical")
        return key

    @classmethod
    def _from_parts(cls, kind_value: str, parts: tuple[object, ...]) -> Self:
        try:
            kind = ArtifactKind(kind_value)
        except ValueError as exc:
            raise ValueError(f"unsupported artifact kind: {kind_value!r}") from exc
        try:
            return cls(kind, cast(tuple[str | int, ...], parts))
        except ValueError as exc:
            raise ValueError("artifact key payload does not match its kind") from exc


def _episode_number(value: int) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"episode must be a positive integer, got {value!r}")
    return value


def _non_empty(field: str, value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _rendition_variant(value: object) -> str:
    if value not in {"post_production", "use_tts"}:
        raise ValueError(f"variant must be 'post_production' or 'use_tts', got {value!r}")
    return cast(str, value)


def _normalize_json(value: object) -> object:
    if value is None or isinstance(value, (str, bool)):
        return value
    if type(value) is int:
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("artifact basis does not permit non-finite numbers")
        return value
    if isinstance(value, Mapping):
        normalized: dict[str, object] = {}
        for raw_key, raw_value in value.items():
            if not isinstance(raw_key, str):
                raise ValueError("artifact basis object keys must be strings")
            normalized[raw_key] = _normalize_json(raw_value)
        return normalized
    if isinstance(value, (list, tuple)):
        return [_normalize_json(item) for item in value]
    raise ValueError(f"artifact basis contains a non-JSON value: {type(value).__name__}")


def normalize_artifact_path(value: object) -> str:
    """Return the canonical project-relative POSIX form of a recorded artifact path.

    This is the single rule for what a registered artifact path may look like:
    project-relative, POSIX-separated, free of traversal, drive letters and
    runtime-owned names. Anything else raises ``ValueError`` — callers that
    only need a verdict catch it rather than re-deriving the rule.
    """

    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
        raise ValueError(f"artifact path must be a non-empty project-relative POSIX path: {value!r}")
    return _normalize_artifact_path(value)


@lru_cache(maxsize=32768)
def _normalize_artifact_path(value: str) -> str:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError(f"artifact path must be valid UTF-8: {value!r}") from exc
    raw_parts = value.split("/")
    path = PurePosixPath(value)
    windows_path = PureWindowsPath(value)
    if (
        path.is_absolute()
        or windows_path.drive
        or any(part in {"", ".", ".."} for part in raw_parts)
        or any(part.rstrip(" .") != part for part in raw_parts)
        or any(":" in part for part in raw_parts)
    ):
        raise ValueError(f"artifact path must be a canonical project-relative POSIX path: {value!r}")
    normalized = path.as_posix()
    if normalized.casefold() in _WINDOWS_RESERVED_ARTIFACT_PATHS:
        raise ValueError(f"runtime-owned path cannot be registered as an artifact: {value!r}")
    return normalized


def encode_target_entries(
    entries: Mapping[ArtifactKey, ArtifactManifestEntry],
) -> dict[str, ArtifactManifestEntry]:
    encoded: dict[str, ArtifactManifestEntry] = {}
    for key, entry in entries.items():
        normalized_path = normalize_artifact_path(entry.artifact_path)
        if normalized_path != entry.artifact_path:
            raise ValueError("manifest target artifact path must be canonical")
        if PREFIXED_DIGEST_RE.fullmatch(entry.basis_digest) is None:
            raise ValueError("manifest target basis digest must be a canonical sha256-v1 digest")
        encoded_key = key.encode()
        if encoded_key in encoded:
            raise ValueError(f"duplicate manifest target key: {encoded_key}")
        encoded[encoded_key] = entry
    return encoded


def encode_optional_entries(
    entries: Mapping[ArtifactKey, ArtifactManifestEntry | None],
) -> dict[str, ArtifactManifestEntry | None]:
    present: dict[ArtifactKey, ArtifactManifestEntry] = {
        key: entry for key, entry in entries.items() if entry is not None
    }
    encoded_present = encode_target_entries(present)
    encoded: dict[str, ArtifactManifestEntry | None] = {}
    for key, entry in entries.items():
        encoded[key.encode()] = encoded_present.get(key.encode()) if entry is not None else None
    return encoded


def entries_match(
    adapter: ArtifactManifestAdapter,
    expected: Mapping[ArtifactKey, ArtifactManifestEntry | None],
) -> bool:
    return all(adapter.get_entry(key) == entry for key, entry in expected.items())


def serialize_manifest(entries: Mapping[str, ArtifactManifestEntry]) -> bytes:
    assert_unique_artifact_paths(entries)
    payload = {
        "entries": {key: _entry_record(entry) for key, entry in entries.items()},
        "hash_algorithm": HASH_ALGORITHM,
        "schema_version": MANIFEST_SCHEMA_VERSION,
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8") + b"\n"


_ENTRY_FIELDS = frozenset({"artifact_path", "basis_digest"})
_CONTENT_FACT_FIELDS = frozenset({"content_digest", "content_size", "content_mtime_ns"})


def _entry_record(entry: ArtifactManifestEntry) -> dict[str, object]:
    """条目落盘的完整字段，含内容事实；判断「写入是否改变了清单」按它比，不按条目相等。"""

    record: dict[str, object] = {"artifact_path": entry.artifact_path, "basis_digest": entry.basis_digest}
    if entry.content is not None:
        record |= {
            "content_digest": entry.content.digest,
            "content_size": entry.content.size,
            "content_mtime_ns": entry.content.mtime_ns,
        }
    return record


def same_entry_records[K](
    left: Mapping[K, ArtifactManifestEntry | None],
    right: Mapping[K, ArtifactManifestEntry | None],
) -> bool:
    """Whether two claim sets would persist identically, content facts included."""

    def records(entries: Mapping[K, ArtifactManifestEntry | None]) -> dict[K, object]:
        return {key: None if entry is None else _entry_record(entry) for key, entry in entries.items()}

    return records(left) == records(right)


def assert_unique_artifact_paths(entries: Mapping[str, ArtifactManifestEntry]) -> None:
    """Reject a target state in which two identities own one formal file."""

    owners: dict[str, str] = {}
    for key, entry in entries.items():
        filesystem_identity = unicodedata.normalize("NFC", entry.artifact_path).casefold()
        owner = owners.get(filesystem_identity)
        if owner is not None and owner != key:
            raise ArtifactManifestError(
                f"formal artifact path is claimed by multiple keys: {entry.artifact_path} ({owner}, {key})"
            )
        owners[filesystem_identity] = key


def encode_artifact_manifest_payload(
    snapshot: ArtifactManifestArchiveSnapshot,
) -> dict[str, object]:
    """Encode complete claims and their formal-byte evidence for an archive."""

    encoded = encode_target_entries(snapshot.entries)
    content_digests: dict[str, str] = {}
    for key, digest in snapshot.content_digests.items():
        if CONTENT_DIGEST_RE.fullmatch(digest) is None:
            raise ValueError("archive artifact content digest must be a lowercase SHA-256 digest")
        content_digests[key.encode()] = digest
    if set(content_digests) != set(encoded):
        raise ValueError("archive artifact content digests must cover the complete Manifest snapshot")
    return {
        "entries": {
            key: {
                "artifact_path": entry.artifact_path,
                "basis_digest": entry.basis_digest,
                "content_digest": content_digests[key],
            }
            for key, entry in sorted(encoded.items())
        },
        "hash_algorithm": HASH_ALGORITHM,
        "schema_version": ARCHIVE_MANIFEST_SCHEMA_VERSION,
    }


def decode_artifact_manifest_payload(payload: object) -> ArtifactManifestArchiveSnapshot:
    """Strictly decode claims and formal-byte evidence from an archive envelope."""

    if not isinstance(payload, dict) or set(payload) != {"entries", "hash_algorithm", "schema_version"}:
        raise ArtifactManifestError("archive artifact manifest has an invalid top-level schema")
    if type(payload["schema_version"]) is not int or payload["schema_version"] != ARCHIVE_MANIFEST_SCHEMA_VERSION:
        raise ArtifactManifestError(
            f"unsupported archive artifact manifest schema_version: {payload['schema_version']!r}"
        )
    if payload["hash_algorithm"] != HASH_ALGORITHM:
        raise ArtifactManifestError(
            f"unsupported archive artifact manifest hash_algorithm: {payload['hash_algorithm']!r}"
        )
    raw_entries = payload["entries"]
    if not isinstance(raw_entries, dict):
        raise ArtifactManifestError("archive artifact manifest entries must be an object")

    entries: dict[ArtifactKey, ArtifactManifestEntry] = {}
    content_digests: dict[ArtifactKey, str] = {}
    encoded_entries: dict[str, ArtifactManifestEntry] = {}
    for encoded_key, raw_entry in raw_entries.items():
        if not isinstance(encoded_key, str):
            raise ArtifactManifestError("archive artifact manifest entry keys must be strings")
        try:
            key = ArtifactKey.decode(encoded_key)
        except ValueError as exc:
            raise ArtifactManifestError(f"archive artifact manifest contains an invalid key: {encoded_key!r}") from exc
        if not isinstance(raw_entry, dict) or set(raw_entry) != {
            "artifact_path",
            "basis_digest",
            "content_digest",
        }:
            raise ArtifactManifestError(f"archive artifact manifest entry has an invalid schema: {encoded_key}")
        artifact_path = raw_entry["artifact_path"]
        basis_digest = raw_entry["basis_digest"]
        content_digest = raw_entry["content_digest"]
        try:
            normalized_path = normalize_artifact_path(artifact_path)
        except (TypeError, ValueError) as exc:
            raise ArtifactManifestError(f"archive artifact manifest entry has an invalid path: {encoded_key}") from exc
        if normalized_path != artifact_path:
            raise ArtifactManifestError(f"archive artifact manifest entry path is not canonical: {encoded_key}")
        if not isinstance(basis_digest, str) or PREFIXED_DIGEST_RE.fullmatch(basis_digest) is None:
            raise ArtifactManifestError(f"archive artifact manifest entry has an invalid basis digest: {encoded_key}")
        if not isinstance(content_digest, str) or CONTENT_DIGEST_RE.fullmatch(content_digest) is None:
            raise ArtifactManifestError(f"archive artifact manifest entry has an invalid content digest: {encoded_key}")
        entry = ArtifactManifestEntry(artifact_path=normalized_path, basis_digest=basis_digest)
        entries[key] = entry
        content_digests[key] = content_digest
        encoded_entries[encoded_key] = entry
    assert_unique_artifact_paths(encoded_entries)
    return ArtifactManifestArchiveSnapshot(entries=entries, content_digests=content_digests)


def _parse_manifest_raw_entries(
    raw: bytes,
    *,
    validate_path_ownership: bool = True,
) -> list[tuple[str, ArtifactKey, ArtifactManifestEntry]]:
    try:
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_reject_duplicate_json_keys)
    except ValueError as exc:
        raise ArtifactManifestError(f"artifact manifest is not valid UTF-8 JSON: {exc}") from exc
    except RecursionError as exc:
        raise ArtifactManifestError("artifact manifest exceeds the JSON nesting limit") from exc
    if not isinstance(payload, dict) or set(payload) != {"entries", "hash_algorithm", "schema_version"}:
        raise ArtifactManifestError("artifact manifest has an invalid top-level schema")
    if type(payload["schema_version"]) is not int or payload["schema_version"] != MANIFEST_SCHEMA_VERSION:
        raise ArtifactManifestError(f"unsupported artifact manifest schema_version: {payload['schema_version']!r}")
    if payload["hash_algorithm"] != HASH_ALGORITHM:
        raise ArtifactManifestError(f"unsupported artifact manifest hash_algorithm: {payload['hash_algorithm']!r}")
    raw_entries = payload["entries"]
    if not isinstance(raw_entries, dict):
        raise ArtifactManifestError("artifact manifest entries must be an object")
    parsed: list[tuple[str, ArtifactKey, ArtifactManifestEntry]] = []
    owners: dict[str, str] | None = {} if validate_path_ownership else None
    for encoded_key, raw_entry in raw_entries.items():
        try:
            decoded_key = ArtifactKey.decode(encoded_key)
        except ValueError as exc:
            raise ArtifactManifestError(f"artifact manifest contains an invalid key: {encoded_key!r}") from exc
        if not isinstance(raw_entry, dict) or set(raw_entry) not in {
            _ENTRY_FIELDS,
            _ENTRY_FIELDS | _CONTENT_FACT_FIELDS,
        }:
            raise ArtifactManifestError(f"artifact manifest entry has an invalid schema: {encoded_key}")
        artifact_path = raw_entry["artifact_path"]
        basis_digest = raw_entry["basis_digest"]
        try:
            normalized_path = normalize_artifact_path(artifact_path)
        except (TypeError, ValueError) as exc:
            raise ArtifactManifestError(f"artifact manifest entry has an invalid path: {encoded_key}") from exc
        if normalized_path != artifact_path:
            raise ArtifactManifestError(f"artifact manifest entry path is not canonical: {encoded_key}")
        if not isinstance(basis_digest, str) or PREFIXED_DIGEST_RE.fullmatch(basis_digest) is None:
            raise ArtifactManifestError(f"artifact manifest entry has an invalid basis digest: {encoded_key}")
        content = None
        if "content_digest" in raw_entry:
            try:
                content = ArtifactContentFacts(
                    digest=raw_entry["content_digest"],
                    size=raw_entry["content_size"],
                    mtime_ns=raw_entry["content_mtime_ns"],
                )
            except ValueError as exc:
                raise ArtifactManifestError(
                    f"artifact manifest entry has invalid content facts: {encoded_key}"
                ) from exc
        if owners is not None:
            filesystem_identity = unicodedata.normalize("NFC", normalized_path).casefold()
            owner = owners.get(filesystem_identity)
            if owner is not None and owner != encoded_key:
                raise ArtifactManifestError(
                    f"formal artifact path is claimed by multiple keys: {normalized_path} ({owner}, {encoded_key})"
                )
            owners[filesystem_identity] = encoded_key
        parsed.append(
            (
                encoded_key,
                decoded_key,
                ArtifactManifestEntry(
                    artifact_path=normalized_path,
                    basis_digest=basis_digest,
                    content=content,
                ),
            )
        )
    return parsed


def parse_manifest(raw: bytes, *, validate_path_ownership: bool = True) -> dict[str, ArtifactManifestEntry]:
    return {
        encoded_key: entry
        for encoded_key, _decoded_key, entry in _parse_manifest_raw_entries(
            raw,
            validate_path_ownership=validate_path_ownership,
        )
    }


def parse_manifest_decoded(
    raw: bytes,
    *,
    validate_path_ownership: bool = True,
) -> dict[ArtifactKey, ArtifactManifestEntry]:
    return {
        decoded_key: entry
        for _encoded_key, decoded_key, entry in _parse_manifest_raw_entries(
            raw,
            validate_path_ownership=validate_path_ownership,
        )
    }


def _reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    payload: dict[str, object] = {}
    for key, value in pairs:
        if key in payload:
            raise ArtifactManifestError(f"artifact manifest contains a duplicate field: {key!r}")
        payload[key] = value
    return payload


__all__ = [
    "ARCHIVE_MANIFEST_SCHEMA_VERSION",
    "CONTENT_FACT_ARTIFACT_KINDS",
    "HASH_ALGORITHM",
    "LOCK_FILENAME",
    "LOCK_TIMEOUT_SECONDS",
    "MANIFEST_FILENAME",
    "MANIFEST_SCHEMA_VERSION",
    "O_NOFOLLOW",
    "PROJECT_LEVEL_ARTIFACT_KINDS",
    "TIMELINE_ARTIFACT_KINDS",
    "ArtifactBasis",
    "ArtifactBasisDescriptor",
    "ArtifactBlocker",
    "ArtifactComparison",
    "ArtifactContentFacts",
    "ArtifactInputClaim",
    "ArtifactKey",
    "ArtifactKeyParts",
    "ArtifactKind",
    "ArtifactManifestAdapter",
    "ArtifactManifestArchiveSnapshot",
    "ArtifactManifestEntry",
    "ArtifactManifestError",
    "ArtifactManifestSnapshot",
    "ArtifactObservation",
    "ArtifactRegistrationError",
    "ArtifactStatus",
    "RuntimeFileReplacedError",
    "StoryboardFormat",
    "_coerce_artifact_basis_descriptor",
    "_coerce_optional_artifact_basis_descriptor",
    "_normalize_artifact_path",
    "assert_unique_artifact_paths",
    "compose_video_artifact_basis",
    "decode_artifact_key_parts",
    "decode_artifact_manifest_payload",
    "encode_artifact_key_parts",
    "encode_artifact_manifest_payload",
    "encode_optional_entries",
    "encode_target_entries",
    "entries_match",
    "normalize_artifact_path",
    "parse_manifest",
    "parse_manifest_decoded",
    "same_entry_records",
    "serialize_manifest",
]
