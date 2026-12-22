"""Authenticated management of global and project skills."""

import gzip
import json
import tarfile
import zipfile
import zlib
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Form, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from arcreel_market_core.market.address import source_identity
from arcreel_market_core.market.fetch import MarketPayloadTooLargeError, MarketTransportError
from lib.agent.profile_frontmatter import parse_skill_text
from lib.agent.skill_files import MAX_BYTES, Scope, Skill
from lib.agent.skill_manager import Action, SkillManager
from lib.agent.skill_packages import GitHubSource, export_zip, preview, search, unpack
from lib.config.repository import SystemSettingRepository
from lib.db import async_session_factory
from lib.db.repositories.market_source_repo import MarketSourceRepository
from lib.infra.api_errors import BadGatewayError, BadRequestError, NotFoundError
from lib.infra.async_thread import run_sync_transaction
from lib.infra.httpx_shared import get_http_client
from lib.market.entries import merge_entries
from lib.market.installations import version_state
from lib.market.skills import skill_entries
from lib.market.sources import PROXY_PREFIX_SETTING
from lib.project.project_manager import get_project_manager

router = APIRouter(prefix="/agent/skills")
project_router = APIRouter(prefix="/projects/{project_name}/agent-skills")


async def _run[T](request: Request, action: Callable[[SkillManager], T]) -> T:
    name = request.path_params.get("project_name")
    try:
        return await run_sync_transaction(lambda: action(SkillManager(get_project_manager(), name)))
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc
    except (ValueError, RecursionError) as exc:
        raise BadRequestError("skill_invalid") from exc


@router.get("")
@project_router.get("")
async def list_skills(request: Request):
    skills = await _run(request, lambda manager: manager.list(detail=True))
    installed = [skill for skill in skills if skill["source_type"] == "market" and "installed_version" in skill]
    if installed:
        async with async_session_factory() as session:
            sources = await MarketSourceRepository(session).list_ordered()
        available = skill_entries(merge_entries(sources, entry_type="skill"))
        for skill in installed:
            identity = (source_identity(skill["source"] or ""), skill["slug"])
            skill["market_state"] = version_state(skill["installed_version"], available.get(identity))
    return {"skills": skills}


@router.get("/search")
async def search_skills(q: Annotated[str, Query(min_length=1, max_length=120)]):
    return {"skills": await search(get_http_client(), q)}


async def _packages(source: str, file: UploadFile | None) -> tuple[list[Skill], GitHubSource | None]:
    try:
        if file is not None:
            data = await file.read(MAX_BYTES + 1)
            return await run_sync_transaction(unpack, data), None
        github = GitHubSource.parse(source)
        async with async_session_factory() as session:
            proxy = await SystemSettingRepository(session).get(PROXY_PREFIX_SETTING)
        data = await github.download(get_http_client(), proxy or "")
        return await run_sync_transaction(unpack, data, github), github
    except MarketTransportError as exc:
        raise BadGatewayError("skill_download_failed") from exc
    except (
        ValueError,
        EOFError,
        RecursionError,
        tarfile.TarError,
        gzip.BadGzipFile,
        zipfile.BadZipFile,
        zlib.error,
        NotImplementedError,
        MarketPayloadTooLargeError,
    ) as exc:
        raise BadRequestError("skill_invalid") from exc


@router.post("/preview")
async def preview_skills(source: Annotated[str, Form(max_length=512)] = "", file: UploadFile | None = None):
    packages, github = await _packages(source, file)
    return {"skills": await preview(get_http_client() if github else None, packages, github)}


@router.post("/install")
@project_router.post("/install")
async def install_skills(
    request: Request,
    selection: Annotated[str, Form()],
    source: Annotated[str, Form(max_length=512)] = "",
    file: UploadFile | None = None,
    confirm_overwrite: Annotated[bool, Form()] = False,
):
    packages, _ = await _packages(source, file)

    def install(manager: SkillManager) -> None:
        hashes = json.loads(selection)
        if not isinstance(hashes, dict):
            raise ValueError("Invalid selection")
        selected = [skill for skill in packages if hashes.get(skill.name) == skill.digest]
        if len(selected) != len(hashes):
            raise BadRequestError("skill_preview_changed")
        manager.change(
            "install",
            "project" if manager.project else "global",
            list(hashes),
            packages=selected,
            confirm_overwrite=confirm_overwrite,
        )

    await _run(request, install)
    return {"success": True}


class Change(BaseModel):
    action: Action
    scope: Scope
    name: str = ""
    content: str | None = Field(default=None, max_length=512 * 1024)
    enabled: bool | None = None
    confirm_overwrite: bool = False


@router.post("")
@project_router.post("")
async def change_skill(request: Request, body: Change):
    def change(manager: SkillManager) -> None:
        name = body.name
        packages = []
        if body.action in {"install", "edit"}:
            text = body.content or ""
            if body.action == "install":
                name = parse_skill_text(text).name
            packages.append(
                Skill(name, {"SKILL.md": text.encode()}, body.scope, {"sourceType": "local", "source": name})
            )
        manager.change(
            body.action,
            body.scope,
            [name],
            packages=packages,
            enabled=body.enabled,
            confirm_overwrite=body.confirm_overwrite,
        )

    await _run(request, change)
    return {"success": True}


@router.get("/{scope}/{name}/export")
@project_router.get("/{scope}/{name}/export")
async def download_skill(request: Request, scope: Scope, name: str):
    content = await _run(request, lambda manager: export_zip(manager.get(scope, name)))
    return Response(
        content, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{name}.zip"'}
    )
