"""端点与技能的本地预检、官方代交和技能投稿包导出。保存投稿状态。"""

import asyncio
import base64
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from arcreel_market_core.market import SKILL_ENTRY_TYPE, InvalidIndexError
from arcreel_market_core.market.skill import build_skill_entry
from lib.agent.skill_files import Skill
from lib.agent.skill_manager import SkillManager
from lib.custom_provider import make_endpoint_key
from lib.db import get_async_session
from lib.db.base import utc_now
from lib.db.models.custom_endpoint import CustomEndpoint
from lib.db.models.market_submission import MarketSubmission
from lib.infra.api_errors import BadGatewayError, BadRequestError, ConflictError, NotFoundError, UnprocessableError
from lib.market.official_service import (
    OfficialServiceError,
    OfficialServiceGateway,
    SubmissionLimits,
    SubmissionStatus,
    get_official_service_gateway,
)
from lib.market.skills import submission_zip
from lib.market.submissions import (
    SUBMISSION_TYPE,
    SubmissionDiagnostic,
    check_submission,
    remote_diagnostics,
    submission_files,
)
from server.http.i18n import Translator
from server.routers.providers._market_installations import run_skill_action

router = APIRouter(prefix="/market/submissions", tags=["Market"])

OfficialService = Annotated[OfficialServiceGateway, Depends(get_official_service_gateway)]
SKILL_SUBMISSION_LIMITS = SubmissionLimits(max_files=64, max_total_bytes=3 * 1024 * 1024)


class SubmissionCapabilitiesResponse(BaseModel):
    supported_types: list[str]
    limits: dict[str, SubmissionLimits]


@router.get("/capabilities")
async def submission_capabilities(official: OfficialService) -> SubmissionCapabilitiesResponse:
    """仅在分享时探测。服务关闭或未配置时不出站，技能代交取服务端和本地上限的较小值。"""
    client = await official.open()
    if client is None:
        return SubmissionCapabilitiesResponse(supported_types=[], limits={})
    capabilities = await client.submission_capabilities()
    limits = capabilities.limits.copy()
    if SKILL_ENTRY_TYPE in capabilities.supported_types:
        local = SKILL_SUBMISSION_LIMITS
        remote = limits.get(SKILL_ENTRY_TYPE, local)
        limits[SKILL_ENTRY_TYPE] = SubmissionLimits(
            max_files=min(local.max_files, remote.max_files),
            max_total_bytes=min(local.max_total_bytes, remote.max_total_bytes),
        )
    return SubmissionCapabilitiesResponse(supported_types=sorted(capabilities.supported_types), limits=limits)


class SubmissionIcon(BaseModel):
    filename: Literal["icon.png", "icon.webp", "icon.svg"]
    content: str


class CheckSubmissionRequest(BaseModel):
    endpoint_id: int = Field(gt=0)
    slug: str = Field(max_length=128)
    icon: SubmissionIcon | None = None


class CreateSubmissionRequest(CheckSubmissionRequest):
    github_username: str | None = Field(default=None, max_length=39)


class SubmissionDiagnosticResponse(BaseModel):
    file: str
    path: str
    code: str
    message: str


class CheckSubmissionResponse(BaseModel):
    diagnostics: list[SubmissionDiagnosticResponse]


SubmissionState = Literal["open", "merged", "closed"]
_STATUSES: dict[str, SubmissionState] = {"open": "open", "merged": "merged", "closed": "closed"}


class MarketSubmissionResponse(BaseModel):
    entry_type: Literal["endpoint", "skill"]
    title: str
    scope: str | None
    project_name: str | None
    endpoint_id: int | None
    endpoint_key: str | None
    endpoint_display_name: str | None
    type: str
    slug: str
    status: SubmissionState
    pr_url: str
    stale: bool


class MarketSubmissionListResponse(BaseModel):
    submissions: list[MarketSubmissionResponse]


def _diagnostics_payload(diagnostics: list[SubmissionDiagnostic], _t: Translator) -> list[dict[str, str]]:
    return [diagnostic.to_payload(_t) for diagnostic in diagnostics]


async def _files_of(session: AsyncSession, body: CheckSubmissionRequest) -> tuple[CustomEndpoint, dict[str, bytes]]:
    endpoint = await session.get(CustomEndpoint, body.endpoint_id)
    if endpoint is None:
        raise NotFoundError("custom_endpoint_not_found")
    icon = None
    if body.icon is not None:
        try:
            icon = (body.icon.filename, base64.b64decode(body.icon.content, validate=True))
        except ValueError as exc:
            raise UnprocessableError("market_submission_icon_encoding_invalid") from exc
    return endpoint, submission_files(endpoint.definition, icon)


def _response(
    row: MarketSubmission, endpoint: CustomEndpoint | None, *, stale: bool = False
) -> MarketSubmissionResponse:
    return MarketSubmissionResponse(
        entry_type="skill" if row.entry_type == "skill" else "endpoint",
        title=row.title,
        scope=row.scope,
        project_name=row.project_name,
        endpoint_id=row.custom_endpoint_id,
        endpoint_key=make_endpoint_key(endpoint.id) if endpoint else None,
        endpoint_display_name=endpoint.display_name if endpoint else None,
        type=row.type,
        slug=row.slug,
        status=_STATUSES[row.status],
        pr_url=row.pr_url,
        stale=stale,
    )


def _fields(status: SubmissionStatus) -> dict[str, str]:
    return {
        "token": status.token,
        "type": status.type,
        "slug": status.slug,
        "status": status.status,
        "pr_url": status.pr_url,
    }


async def _record_submission(
    session: AsyncSession, endpoint: CustomEndpoint, status: SubmissionStatus
) -> MarketSubmissionResponse:
    """以本次提交覆盖该端点的记录；同一开放 PR 令牌改由新端点或已删端点后续提交时原子接管。"""
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(select(func.pg_advisory_xact_lock(func.hashtext("market_submission"))))
    await session.execute(
        delete(MarketSubmission).where(
            MarketSubmission.custom_endpoint_id == endpoint.id,
            MarketSubmission.token != status.token,
        )
    )
    values = {
        **_fields(status),
        "custom_endpoint_id": endpoint.id,
        "title": endpoint.display_name,
        "submitted_at": utc_now(),
    }
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    stmt = insert(MarketSubmission).values(entry_type="endpoint", **values)
    row = (
        await session.scalars(
            stmt.on_conflict_do_update(
                index_elements=[MarketSubmission.entry_type, MarketSubmission.token],
                set_={name: stmt.excluded[name] for name in values},
            ).returning(MarketSubmission)
        )
    ).one()
    return _response(row, endpoint)


@router.post("/check", response_model=CheckSubmissionResponse)
async def check(
    body: CheckSubmissionRequest, _t: Translator, session: AsyncSession = Depends(get_async_session)
) -> CheckSubmissionResponse:
    """本地市场校验与疑似字面凭证检查；诊断均阻断分享，不出站。"""
    _, files = await _files_of(session, body)
    diagnostics = _diagnostics_payload(await asyncio.to_thread(check_submission, body.slug, files), _t)
    return CheckSubmissionResponse(diagnostics=[SubmissionDiagnosticResponse(**item) for item in diagnostics])


@router.post("", response_model=MarketSubmissionResponse)
async def create_submission(
    body: CreateSubmissionRequest,
    official: OfficialService,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> MarketSubmissionResponse:
    """本地预检通过后经官方服务创建提交；官方服务的错误码与状态码原样落到本地响应。"""
    endpoint, files = await _files_of(session, body)
    if diagnostics := await asyncio.to_thread(check_submission, body.slug, files):
        raise UnprocessableError("market_submission_invalid").with_diagnostic(
            {"diagnostics": _diagnostics_payload(diagnostics, _t)}
        )
    status = await _submit(official, _t, SUBMISSION_TYPE, body.slug, files, body.github_username)
    response = await _record_submission(session, endpoint, status)
    await session.commit()
    return response


async def _submit(
    official: OfficialServiceGateway,
    _t: Translator,
    entry_type: str,
    slug: str,
    files: dict[str, bytes],
    username: str | None,
) -> SubmissionStatus:
    client = await official.require()
    try:
        return await client.create_submission(type=entry_type, slug=slug, files=files, github_username=username or None)
    except OfficialServiceError as exc:
        if exc.code == "submission_invalid":
            exc.with_diagnostic(
                {
                    "official_service": {"code": exc.code, "params": exc.remote_params},
                    "diagnostics": _diagnostics_payload(remote_diagnostics(exc.remote_params), _t),
                }
            )
        raise


@router.get("", response_model=MarketSubmissionListResponse)
async def list_submissions(
    official: OfficialService, session: AsyncSession = Depends(get_async_session)
) -> MarketSubmissionListResponse:
    """本地记录的提交，按提交时间倒序；未采纳的逐个向官方服务刷新一次，官方服务不可达时不再继续出站。"""
    client = await official.require()
    newest_first = (MarketSubmission.submitted_at.desc(), MarketSubmission.id.desc())
    pending = (
        await session.execute(
            select(MarketSubmission.id, MarketSubmission.token)
            .where(MarketSubmission.status != "merged")
            .order_by(*newest_first)
        )
    ).all()
    refreshed: list[tuple[int, str, SubmissionStatus]] = []
    stale: set[int] = set()
    reachable = True
    for submission_id, token in pending:
        if not reachable:
            stale.add(submission_id)
            continue
        try:
            refreshed.append((submission_id, token, await client.submission_status(token)))
        except OfficialServiceError:
            stale.add(submission_id)
        except BadGatewayError:
            reachable = False
            stale.add(submission_id)
    for submission_id, token, status in refreshed:
        await session.execute(
            update(MarketSubmission)
            .where(MarketSubmission.id == submission_id, MarketSubmission.token == token)
            .values(**_fields(status))
        )
    await session.commit()
    rows = (
        await session.execute(
            select(MarketSubmission, CustomEndpoint)
            .outerjoin(CustomEndpoint)
            .order_by(*newest_first)
            .execution_options(populate_existing=True)
        )
    ).all()
    return MarketSubmissionListResponse(
        submissions=[_response(row, endpoint, stale=row.id in stale) for row, endpoint in rows]
    )


class SkillDraft(BaseModel):
    title: str = Field(default="", max_length=128)
    description: str = Field(default="", max_length=2048)
    author: str = Field(default="", max_length=128)
    github_username: str | None = Field(default=None, max_length=39)
    project: str | None = None
    name: str = Field(min_length=1, max_length=64)


class CheckedSkillDraft(SkillDraft):
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")


def _skill_draft(manager: SkillManager, body: SkillDraft) -> tuple[Skill, list[SubmissionDiagnostic]]:
    skill = manager.get("project" if manager.project else "global", body.name)
    if skill.entry.get("sourceType", "local") != "local":
        raise BadRequestError("skill_invalid")
    try:
        try:
            meta = skill.metadata()
        except ValueError:
            # Let the market validator report localized diagnostics for malformed source YAML.
            build_skill_entry(skill.name, skill.files)
            raise
        skill = skill.with_frontmatter(
            name=skill.name,
            title=body.title.strip() or meta.title or skill.name,
            description=body.description.strip(),
            author=body.author.strip() or meta.author or (body.github_username or "").strip(),
        )
        build_skill_entry(skill.name, skill.files)
    except InvalidIndexError as exc:
        return skill, [SubmissionDiagnostic(issue.file, issue.path, issue.message) for issue in exc.issues]
    return skill, []


async def _checked_draft(body: CheckedSkillDraft, _t: Translator) -> Skill:
    skill, issues = await run_skill_action(body.project, lambda manager: _skill_draft(manager, body))
    if issues:
        raise UnprocessableError("market_submission_invalid").with_diagnostic(
            {"diagnostics": _diagnostics_payload(issues, _t)}
        )
    if await asyncio.to_thread(lambda: skill.digest) != body.digest:
        raise ConflictError("skill_preview_changed")
    return skill


@router.post("/skills/check")
async def check_skill(body: SkillDraft, _t: Translator):
    skill, issues = await run_skill_action(body.project, lambda manager: _skill_draft(manager, body))
    if issues:
        return {"diagnostics": _diagnostics_payload(issues, _t)}
    return {
        "diagnostics": [],
        "digest": await asyncio.to_thread(lambda: skill.digest),
        "files": sorted(skill.files),
        "total_bytes": sum(map(len, skill.files.values())),
    }


@router.post("/skills/export")
async def export_skill_submission(body: CheckedSkillDraft, _t: Translator) -> Response:
    skill = await _checked_draft(body, _t)
    return Response(
        await asyncio.to_thread(submission_zip, skill),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{skill.name}-market.zip"'},
    )


@router.post("/skills")
async def submit_skill(
    body: CheckedSkillDraft,
    official: OfficialService,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
):
    skill = await _checked_draft(body, _t)
    limits = SKILL_SUBMISSION_LIMITS
    if len(skill.files) > limits.max_files:
        raise UnprocessableError("official_service_error_submission_too_many_files", limit=limits.max_files)
    if sum(map(len, skill.files.values())) > limits.max_total_bytes:
        raise UnprocessableError("official_service_error_submission_too_large", limit_bytes=limits.max_total_bytes)
    status = await _submit(official, _t, SKILL_ENTRY_TYPE, skill.name, skill.files, body.github_username)
    values = {
        **_fields(status),
        "scope": skill.scope,
        "project_name": body.project,
        "title": skill.metadata().title or skill.name,
        "submitted_at": utc_now(),
    }
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    stmt = insert(MarketSubmission).values(entry_type=SKILL_ENTRY_TYPE, **values)
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=[MarketSubmission.entry_type, MarketSubmission.token],
            set_={name: stmt.excluded[name] for name in values},
        )
    )
    await session.commit()
    return {"type": status.type, "slug": status.slug, "pr_url": status.pr_url, "status": status.status}
