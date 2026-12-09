"""Real-SQLite integration tests for resolving builtin vs DB-stored custom endpoint specs."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from arcreel_market_core.video_backend_contract import ReferenceAudioMode
from lib.custom_provider import make_endpoint_key
from lib.custom_provider.endpoint_resolution import endpoint_spec_from_row, resolve_endpoint_spec
from lib.custom_provider.endpoints import get_endpoint_spec
from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository
from tests.factories import custom_endpoint_definition


async def _store(session: AsyncSession, definition: dict) -> int:
    row = await CustomEndpointRepository(session).create(
        definition=definition,
        kind="declarative",
        schema_version="1.0.0",
        media_type="video",
        display_name=definition["meta"]["name"],
    )
    await session.commit()
    return row.id


async def test_spec_from_db_row_projects_identity_and_capabilities(db_session: AsyncSession):
    definition = custom_endpoint_definition()
    definition["inputs"]["voice"] = {"source": "reference_audio_files", "encoding": "base64"}
    definition["submit"]["body"]["voices"] = [{"$each": {"in": "inputs.voice", "as": "clip", "item": "{{ clip }}"}}]
    definition["capabilities"] = {
        "first_frame": True,
        "reference_audio_mode": "direct",
        "max_reference_audio_count": 2,
    }
    endpoint_id = await _store(db_session, definition)
    row = await CustomEndpointRepository(db_session).get(endpoint_id)
    assert row is not None

    spec = endpoint_spec_from_row(row)
    assert spec.key == f"ce-{endpoint_id}"
    assert (spec.media_type, spec.source, spec.family, spec.kind) == ("video", "custom", "custom", "declarative")
    assert spec.display_name == "示例端点"
    assert spec.request_method == "POST"
    assert spec.request_path_template == "/v1/video/create"
    assert spec.reference_audio_capable is True
    assert spec.video_caps_for_model is not None
    assert spec.video_caps_for_model("m", None).reference_audio_mode is ReferenceAudioMode.DIRECT


async def test_resolve_endpoint_spec_builtin_custom_live_update_and_unknowns(db_session: AsyncSession):
    repo = CustomEndpointRepository(db_session)
    assert await resolve_endpoint_spec("openai-video", repo.get) is get_endpoint_spec("openai-video")

    endpoint_id = await _store(db_session, custom_endpoint_definition())
    spec = await resolve_endpoint_spec(make_endpoint_key(endpoint_id), repo.get)
    assert spec.display_name == "示例端点"

    renamed = custom_endpoint_definition(meta={"name": "改名后", "author": "ArcReel", "version": "0.2.0"})
    await repo.update(
        endpoint_id,
        definition=renamed,
        kind="declarative",
        schema_version="1.0.0",
        media_type="video",
        display_name="改名后",
    )
    await db_session.commit()
    assert (await resolve_endpoint_spec(make_endpoint_key(endpoint_id), repo.get)).display_name == "改名后"

    for bad_key in (
        "ce-404",
        "ce-not-a-number",
        "ce-",
        "ce-0",
        "ce-03",
        "ce- 3",
        "ce-+3",
        "ce--3",
        "ce-٣",
        "ce-3_0",
        "ce-3\n",
        "no-such-endpoint",
    ):
        with pytest.raises(ValueError, match="unknown endpoint"):
            await resolve_endpoint_spec(bad_key, repo.get)
