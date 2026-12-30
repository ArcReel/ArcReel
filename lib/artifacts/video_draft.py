"""视频样片（Draft）与一键转高清正片的强类型元数据、归属校验与安全投影（ADR 0030）。"""

import functools
import hashlib
import hmac
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, model_validator

from arcreel_market_core.video_backend_contract import DraftExpirySource, ProviderDraftOutput

if TYPE_CHECKING:
    from lib.artifacts.version_manager import VersionManager

VIDEO_STAGE_METADATA_KEY = "video_stage"
VIDEO_OPERATION_DRAFT_UPGRADE = "draft_upgrade"
DEFAULT_EXPIRY_SAFETY_MARGIN_SECONDS = 60
EXPIRING_SOON_WINDOW_HOURS = 48

VideoArtifactRole = Literal["draft", "final"]
DraftStatus = Literal["upgradable", "expiring_soon", "expired", "invalidated", "incompatible", "unsupported"]
DraftIneligibilityReason = Literal[
    "not_draft",
    "draft_ref_missing",
    "draft_invalidated",
    "draft_expired",
    "draft_upgrade_unsupported",
    "draft_provider_mismatch",
    "draft_endpoint_mismatch",
    "draft_model_mismatch",
    "draft_base_url_mismatch",
    "draft_credential_mismatch",
    "draft_resolution_unsupported",
]


class DraftExpiredError(RuntimeError):
    """上游供应商确认该样片引用已过期或不存在，触发回标失效避免重复扣费。"""

    def __init__(self, message: str = "provider draft expired or not found", *, code: str = "draft_expired_upstream"):
        self.code = code
        super().__init__(message)


def normalize_base_url(url: str | None) -> str:
    """规范化用于归属比较的服务地址（去首尾空白与末尾斜杠，协议和域名小写）。"""
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if parsed.scheme and parsed.netloc:
        path = parsed.path.rstrip("/")
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}"
    return raw.rstrip("/").lower()


_DRAFT_CREDENTIAL_SALT = b"arcreel-draft-cred-v1"


@functools.lru_cache(maxsize=64)
def _scrypt_draft_credential(material: bytes) -> str:
    return hashlib.scrypt(material, salt=_DRAFT_CREDENTIAL_SALT, n=16384, r=8, p=1, dklen=16).hex()[:16]


def credential_fingerprint(*parts: str | None) -> str | None:
    """生成生效凭证的不可逆短指纹，不含明文密钥，用于检测跨账号/切凭证（ADR 0023 / 0027）。"""
    cleaned = [part.strip() for part in parts if isinstance(part, str) and part.strip()]
    if not cleaned:
        return None
    material = "\x1f".join(cleaned).encode("utf-8")
    return _scrypt_draft_credential(material)


def parse_iso_utc(value: str | None) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def format_iso_utc(dt: datetime) -> str:
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class ProviderDraftRef(BaseModel):
    """厂商侧样片引用与不可变归属绑定（兼容 ADR 0011 归属语义）。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider_draft_id: str = Field(min_length=1)
    provider_id: str = Field(min_length=1)
    endpoint_key: str = Field(min_length=1)
    provider_model_id: str = Field(min_length=1)
    backend_model_id: str = Field(min_length=1)
    submitted_base_url: str = ""
    credential_fingerprint: str | None = None
    draft_resolution: str = Field(min_length=1)
    duration_seconds: int = Field(ge=1)
    aspect_ratio: str = Field(min_length=1)
    generate_audio: bool = True
    expires_at: str | None = None
    expires_at_source: DraftExpirySource = "unknown"
    invalidated_at: str | None = None
    invalidated_reason: str | None = None


class DraftProvenance(BaseModel):
    """高清正片指向所基于的样片版本溯源。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_version: int = Field(ge=1)
    source_content_version_id: str | None = None
    provider_draft_id: str = Field(min_length=1)
    target_resolution: str = Field(min_length=1)


class VideoStageMetadata(BaseModel):
    """视频版本角色与样片/正片关联元数据；历史版本缺省视为 ``role='final'``。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    role: VideoArtifactRole = "final"
    draft_ref: ProviderDraftRef | None = None
    upgraded_from: DraftProvenance | None = None

    @model_validator(mode="after")
    def _enforce_role_invariants(self) -> VideoStageMetadata:
        if self.role == "draft":
            if self.draft_ref is None:
                raise ValueError("draft video stage requires draft_ref")
            if self.upgraded_from is not None:
                raise ValueError("draft video stage cannot carry upgraded_from")
        elif self.draft_ref is not None:
            raise ValueError("final video stage cannot carry draft_ref")
        return self


@dataclass(frozen=True, slots=True)
class DraftUpgradeBinding:
    """当前可用供应商调用上下文，用于校验样片归属与可执行转正片分辨率。"""

    provider_id: str
    endpoint_key: str
    provider_model_id: str
    backend_model_id: str
    base_url: str = ""
    credential_fingerprint: str | None = None
    can_upgrade: bool = False
    upgrade_resolutions: tuple[str, ...] = ()
    ttl_hours: int | None = None


@dataclass(frozen=True, slots=True)
class DraftEligibility:
    """单版样片的转正片资格判定结果。"""

    eligible: bool
    status: DraftStatus | None
    reason: DraftIneligibilityReason | None
    expires_at: str | None
    remaining_seconds: int | None
    resolved_target_resolution: str | None
    available_upgrade_resolutions: tuple[str, ...]


def parse_video_stage(record: Mapping[str, Any] | None) -> VideoStageMetadata:
    """从版本记录解析 ``video_stage``；历史版本缺省返回正片角色。"""
    if not isinstance(record, Mapping):
        return VideoStageMetadata(role="final")
    raw = record.get(VIDEO_STAGE_METADATA_KEY)
    if raw is None:
        return VideoStageMetadata(role="final")
    if isinstance(raw, VideoStageMetadata):
        return raw
    return VideoStageMetadata.model_validate(raw)


def build_draft_stage_metadata(
    *,
    draft_output: ProviderDraftOutput,
    provider_id: str,
    endpoint_key: str,
    provider_model_id: str,
    backend_model_id: str,
    submitted_base_url: str,
    cred_fingerprint: str | None,
    duration_seconds: int,
    aspect_ratio: str,
    generate_audio: bool,
    ttl_hours: int | None = None,
    completed_at: datetime | None = None,
) -> VideoStageMetadata:
    """从样片生成结果与提交归属构建 ``VideoStageMetadata(role='draft')``。"""
    expires_at = draft_output.expires_at
    expires_at_source: DraftExpirySource = draft_output.expires_at_source
    if expires_at is None and ttl_hours is not None and ttl_hours > 0:
        anchor = (completed_at or datetime.now(UTC)).astimezone(UTC)
        expires_at = format_iso_utc(anchor + timedelta(hours=ttl_hours))
        expires_at_source = "contract_ttl"
    elif expires_at is not None and expires_at_source == "unknown":
        expires_at_source = "provider"
    return VideoStageMetadata(
        role="draft",
        draft_ref=ProviderDraftRef(
            provider_draft_id=draft_output.provider_draft_id,
            provider_id=provider_id,
            endpoint_key=endpoint_key,
            provider_model_id=provider_model_id,
            backend_model_id=backend_model_id,
            submitted_base_url=normalize_base_url(submitted_base_url),
            credential_fingerprint=cred_fingerprint,
            draft_resolution=draft_output.draft_resolution.strip().lower(),
            duration_seconds=duration_seconds,
            aspect_ratio=aspect_ratio,
            generate_audio=generate_audio,
            expires_at=expires_at,
            expires_at_source=expires_at_source,
        ),
    )


def build_upgraded_stage_metadata(
    *,
    source_version: int,
    source_content_version_id: str | None,
    provider_draft_id: str,
    target_resolution: str,
) -> VideoStageMetadata:
    """构建由样片升级而来的高清正片版本元数据。"""
    return VideoStageMetadata(
        role="final",
        upgraded_from=DraftProvenance(
            source_version=source_version,
            source_content_version_id=source_content_version_id,
            provider_draft_id=provider_draft_id,
            target_resolution=target_resolution.strip().lower(),
        ),
    )


def _pick_default_upgrade_resolution(resolutions: tuple[str, ...]) -> str | None:
    if not resolutions:
        return None
    lowered = tuple(r.strip().lower() for r in resolutions if r.strip())
    if "1080p" in lowered:
        return "1080p"
    return lowered[0] if lowered else None


def evaluate_draft_eligibility(
    record: Mapping[str, Any] | None,
    *,
    binding: DraftUpgradeBinding | None,
    target_resolution: str | None = None,
    now: datetime | None = None,
    safety_margin_seconds: int = DEFAULT_EXPIRY_SAFETY_MARGIN_SECONDS,
) -> DraftEligibility:
    """纯函数：校验一版视频是否为有效可升级样片、归属是否一致以及剩余有效期。"""
    stage = parse_video_stage(record)
    if stage.role != "draft":
        return DraftEligibility(
            eligible=False,
            status=None,
            reason="not_draft",
            expires_at=None,
            remaining_seconds=None,
            resolved_target_resolution=None,
            available_upgrade_resolutions=(),
        )
    ref = stage.draft_ref
    if ref is None:
        return DraftEligibility(
            eligible=False,
            status="invalidated",
            reason="draft_ref_missing",
            expires_at=None,
            remaining_seconds=None,
            resolved_target_resolution=None,
            available_upgrade_resolutions=(),
        )

    current_time = (now or datetime.now(UTC)).astimezone(UTC)
    expiry_dt = parse_iso_utc(ref.expires_at)
    remaining_seconds: int | None = None
    if expiry_dt is not None:
        remaining_seconds = int((expiry_dt - current_time).total_seconds())

    if ref.invalidated_at is not None:
        return DraftEligibility(
            eligible=False,
            status="invalidated",
            reason="draft_invalidated",
            expires_at=ref.expires_at,
            remaining_seconds=remaining_seconds,
            resolved_target_resolution=None,
            available_upgrade_resolutions=(),
        )

    if remaining_seconds is not None and remaining_seconds <= max(0, safety_margin_seconds):
        return DraftEligibility(
            eligible=False,
            status="expired",
            reason="draft_expired",
            expires_at=ref.expires_at,
            remaining_seconds=max(remaining_seconds, 0),
            resolved_target_resolution=None,
            available_upgrade_resolutions=(),
        )

    if binding is None:
        return DraftEligibility(
            eligible=False,
            status="incompatible",
            reason="draft_provider_mismatch",
            expires_at=ref.expires_at,
            remaining_seconds=remaining_seconds,
            resolved_target_resolution=None,
            available_upgrade_resolutions=(),
        )

    if binding.provider_id != ref.provider_id:
        return DraftEligibility(
            eligible=False,
            status="incompatible",
            reason="draft_provider_mismatch",
            expires_at=ref.expires_at,
            remaining_seconds=remaining_seconds,
            resolved_target_resolution=None,
            available_upgrade_resolutions=(),
        )
    if binding.endpoint_key != ref.endpoint_key:
        return DraftEligibility(
            eligible=False,
            status="incompatible",
            reason="draft_endpoint_mismatch",
            expires_at=ref.expires_at,
            remaining_seconds=remaining_seconds,
            resolved_target_resolution=None,
            available_upgrade_resolutions=(),
        )
    if binding.backend_model_id != ref.backend_model_id:
        return DraftEligibility(
            eligible=False,
            status="incompatible",
            reason="draft_model_mismatch",
            expires_at=ref.expires_at,
            remaining_seconds=remaining_seconds,
            resolved_target_resolution=None,
            available_upgrade_resolutions=(),
        )
    ref_base = normalize_base_url(ref.submitted_base_url)
    binding_base = normalize_base_url(binding.base_url)
    if ref_base and binding_base and ref_base != binding_base:
        return DraftEligibility(
            eligible=False,
            status="incompatible",
            reason="draft_base_url_mismatch",
            expires_at=ref.expires_at,
            remaining_seconds=remaining_seconds,
            resolved_target_resolution=None,
            available_upgrade_resolutions=(),
        )
    if (
        ref.credential_fingerprint is not None
        and binding.credential_fingerprint is not None
        and not hmac.compare_digest(ref.credential_fingerprint, binding.credential_fingerprint)
    ):
        return DraftEligibility(
            eligible=False,
            status="incompatible",
            reason="draft_credential_mismatch",
            expires_at=ref.expires_at,
            remaining_seconds=remaining_seconds,
            resolved_target_resolution=None,
            available_upgrade_resolutions=(),
        )
    if not binding.can_upgrade or not binding.upgrade_resolutions:
        return DraftEligibility(
            eligible=False,
            status="unsupported",
            reason="draft_upgrade_unsupported",
            expires_at=ref.expires_at,
            remaining_seconds=remaining_seconds,
            resolved_target_resolution=None,
            available_upgrade_resolutions=(),
        )

    available = tuple(dict.fromkeys(r.strip().lower() for r in binding.upgrade_resolutions if r.strip()))
    resolved_target = (
        target_resolution.strip().lower()
        if isinstance(target_resolution, str) and target_resolution.strip()
        else _pick_default_upgrade_resolution(available)
    )
    if resolved_target is None or resolved_target not in available:
        return DraftEligibility(
            eligible=False,
            status="unsupported",
            reason="draft_resolution_unsupported",
            expires_at=ref.expires_at,
            remaining_seconds=remaining_seconds,
            resolved_target_resolution=None,
            available_upgrade_resolutions=available,
        )

    expiring_soon = remaining_seconds is not None and remaining_seconds <= EXPIRING_SOON_WINDOW_HOURS * 3600
    return DraftEligibility(
        eligible=True,
        status="expiring_soon" if expiring_soon else "upgradable",
        reason=None,
        expires_at=ref.expires_at,
        remaining_seconds=remaining_seconds,
        resolved_target_resolution=resolved_target,
        available_upgrade_resolutions=available,
    )


def project_video_stage_summary(
    record: Mapping[str, Any] | None,
    *,
    binding: DraftUpgradeBinding | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """对外只读投影：隐藏内部 ``provider_draft_id`` 与 ``credential_fingerprint``。"""
    stage = parse_video_stage(record)
    if stage.role == "final":
        return {
            "role": "final",
            "draft_status": None,
            "draft_resolution": None,
            "draft_expires_at": None,
            "draft_remaining_seconds": None,
            "draft_upgrade_resolutions": [],
            "draft_unavailable_reason": None,
            "upgraded_from_version": stage.upgraded_from.source_version if stage.upgraded_from else None,
            "upgraded_target_resolution": stage.upgraded_from.target_resolution if stage.upgraded_from else None,
        }
    eligibility = evaluate_draft_eligibility(record, binding=binding, now=now)
    ref = stage.draft_ref
    return {
        "role": "draft",
        "draft_status": eligibility.status,
        "draft_resolution": ref.draft_resolution if ref else None,
        "draft_expires_at": ref.expires_at if ref else None,
        "draft_remaining_seconds": eligibility.remaining_seconds,
        "draft_upgrade_resolutions": list(eligibility.available_upgrade_resolutions),
        "draft_unavailable_reason": None if eligibility.eligible else eligibility.reason,
        "upgraded_from_version": None,
        "upgraded_target_resolution": None,
    }


def find_existing_upgrade_version(
    records: Sequence[Mapping[str, Any]],
    *,
    source_version: int,
    source_content_version_id: str | None,
    target_resolution: str,
) -> int | None:
    """检查同资源历史版本中是否已存在基于该样片与同目标分辨率生成的正片版本。"""
    normalized_target = target_resolution.strip().lower()
    for record in records:
        stage = parse_video_stage(record)
        provenance = stage.upgraded_from
        if provenance is None:
            continue
        if provenance.target_resolution.strip().lower() != normalized_target:
            continue
        same_source = (
            source_content_version_id is not None
            and provenance.source_content_version_id is not None
            and provenance.source_content_version_id == source_content_version_id
        ) or provenance.source_version == source_version
        if same_source and isinstance(record.get("version"), int):
            return record["version"]
    return None


def invalidate_draft_version(
    versions: VersionManager,
    resource_type: str,
    resource_id: str,
    version: int,
    *,
    reason: str = "upstream_expired",
    now: datetime | None = None,
) -> bool:
    """上游确认样片失效后回标该版本的 ``draft_ref.invalidated_*``，阻止重复扣费。"""
    raw = versions.get_version_metadata(resource_type, resource_id, version, VIDEO_STAGE_METADATA_KEY)
    if raw is None:
        return False
    stage = VideoStageMetadata.model_validate(raw)
    if stage.role != "draft" or stage.draft_ref is None:
        return False
    updated_ref = stage.draft_ref.model_copy(
        update={
            "invalidated_at": format_iso_utc(now or datetime.now(UTC)),
            "invalidated_reason": reason,
        }
    )
    updated_stage = stage.model_copy(update={"draft_ref": updated_ref})
    return versions.update_version_metadata(
        resource_type,
        resource_id,
        version,
        **{VIDEO_STAGE_METADATA_KEY: updated_stage.model_dump(mode="json")},
    )
