"""Reproducible generator for ArcReel v0.40.0 (199a2831a) golden upgrade fixtures.

Run inside a clean v0.40.0 checkout exported from commit 199a2831a976dd4f3d98f0ecb459f532adbfb6ae:

    mkdir -p /tmp/arcreel-v0.40.0
    git archive 199a2831a | tar -x -C /tmp/arcreel-v0.40.0
    (cd /tmp/arcreel-v0.40.0 && uv sync --no-dev --frozen)
    (cd /tmp/arcreel-v0.40.0 && PYTHON_DOTENV_DISABLED=1 ARCREEL_SKIP_LEGACY_LOG_MIGRATION=1 \\
      uv run --no-dev python /path/to/repo/tests/fixtures/released_archives/generate_v040_fixtures.py \\
      --output-dir /path/to/repo/tests/fixtures/released_archives/v0.40.0)

Pass ``--postgres-url`` to seed an empty PostgreSQL database with identical v0.40.0 rows
and export ``arcreel_postgres.sql`` (via local ``pg_dump`` or ``--pg-dump-docker-container``).

Prerequisites on ``PATH``: ``ffprobe`` and ``ffmpeg`` with ``libx264`` encoder support.
"""

import argparse
import asyncio
import hashlib
import importlib
import json
import os
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import wave
import zipfile
import zlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_FIXED_TS = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
_PROJECT_NAME = "golden-v040"
_PROJECT_KEY = "-arcreel-fixtures-golden-v040"


def _make_png(rgb: tuple[int, int, int]) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    r, g, b = rgb
    ihdr = struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + bytes([r, g, b]) * 2 for _ in range(2))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def _make_wav(period: int, amplitude: int, *, samples: int = 400) -> bytes:
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        with wave.open(str(tmp_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(8000)
            frames = [int(amplitude * (((i % period) / period) * 2.0 - 1.0)) for i in range(samples)]
            wf.writeframes(struct.pack(f"<{samples}h", *frames))
        return tmp_path.read_bytes()
    finally:
        tmp_path.unlink(missing_ok=True)


def _make_mp4(color_hex: str = "0x1e293b") -> bytes:
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color=c={color_hex}:s=64x64:d=0.1:r=10",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-crf",
                "35",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(tmp_path),
            ],
            check=True,
        )
        return tmp_path.read_bytes()
    finally:
        tmp_path.unlink(missing_ok=True)


def _verify_media_with_ffprobe(path: Path, expected_codec_type: str) -> dict[str, Any]:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=format_name,duration:stream=codec_type,codec_name,width,height,sample_rate,channels",
            "-of",
            "json",
            str(path),
        ],
        text=True,
    )
    info = json.loads(out)
    streams = info.get("streams") or []
    if not any(s.get("codec_type") == expected_codec_type for s in streams):
        raise RuntimeError(f"ffprobe did not find {expected_codec_type} stream in {path}: {info}")
    return info


def _compact_sqlite(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("PRAGMA page_size=1024")
        conn.execute("VACUUM")
        conn.commit()
    finally:
        conn.close()
    for suffix in ("-wal", "-shm", "-journal"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)


async def _seed_v040_database(database_url: str, data_dir: Path) -> dict[str, Any]:
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    os.environ["ARCREEL_SKIP_LEGACY_LOG_MIGRATION"] = "1"
    os.environ["ARCREEL_DATA_DIR"] = str(data_dir)
    os.environ["DATABASE_URL"] = database_url

    sa = importlib.import_module("sqlalchemy")
    sa_async = importlib.import_module("sqlalchemy.ext.asyncio")
    sa_pool = importlib.import_module("sqlalchemy.pool")
    db_mod = importlib.import_module("lib.db")
    cred_mod = importlib.import_module("lib.db.models.credential")
    asset_lib_mod = importlib.import_module("lib.db.models.asset_library")
    custom_mod = importlib.import_module("lib.db.models.custom_provider")
    agent_cred_mod = importlib.import_module("lib.db.models.agent_credential")
    config_mod = importlib.import_module("lib.db.models.config")
    task_mod = importlib.import_module("lib.db.models.task")
    session_mod = importlib.import_module("lib.db.models.session")
    session_event_mod = importlib.import_module("lib.db.models.session_event")
    store_mod = importlib.import_module("lib.agent.agent_session_store.store")
    tiers_mod = importlib.import_module("lib.agent.credential_tiers")
    providers_mod = importlib.import_module("lib.backends.providers")
    metering_mod = importlib.import_module("lib.billing.metering")
    usage_repo_mod = importlib.import_module("lib.db.repositories.usage_repo")

    engine = sa_async.create_async_engine(database_url, poolclass=sa_pool.NullPool)
    sessions = sa_async.async_sessionmaker(engine, expire_on_commit=False)

    try:
        with db_mod.bind_runtime_database(engine=engine, session_factory=sessions):
            await db_mod.init_db()

        async with sessions() as session:
            creds = [
                cred_mod.ProviderCredential(
                    provider="ark-agent-plan",
                    name="Fixture Ark Agent Plan",
                    api_key="ark-fixture-plan-token-0001",
                    is_active=True,
                    created_at=_FIXED_TS,
                    updated_at=_FIXED_TS,
                ),
                cred_mod.ProviderCredential(
                    provider="gemini-aistudio",
                    name="Fixture Gemini Metered",
                    api_key="gm-fixture-metered-token-0002",
                    is_active=True,
                    created_at=_FIXED_TS,
                    updated_at=_FIXED_TS,
                ),
                cred_mod.ProviderCredential(
                    provider="ark",
                    name="Fixture Ark Metered",
                    api_key="vk-fixture-metered-token-0003",
                    is_active=True,
                    created_at=_FIXED_TS,
                    updated_at=_FIXED_TS,
                ),
            ]
            session.add_all(creds)
            await session.flush()

            ephemeral_creds = [
                cred_mod.ProviderCredential(
                    provider="openai",
                    name=f"Deleted Fixture Credential {idx}",
                    api_key=f"deleted-fixture-token-{idx:04d}",
                    is_active=False,
                    created_at=_FIXED_TS,
                    updated_at=_FIXED_TS,
                )
                for idx in range(4, 8)
            ]
            session.add_all(ephemeral_creds)
            await session.flush()
            for item in ephemeral_creds:
                await session.delete(item)
            await session.flush()

            account = asset_lib_mod.AssetLibraryAccount(
                site="cn",
                name="Fixture Library Account",
                region="cn-beijing",
                project_name="default",
                access_key_id="ak-fixture-0001",
                secret_access_key="sk-fixture-0001",
                created_at=_FIXED_TS,
                updated_at=_FIXED_TS,
            )
            session.add(account)
            await session.flush()

            session.add(
                asset_lib_mod.AssetLibraryBinding(
                    account_id=account.id,
                    credential_type="builtin",
                    credential_id=7,
                    confirmed_fingerprint="a" * 64,
                    confirmed_at=_FIXED_TS,
                    created_at=_FIXED_TS,
                    updated_at=_FIXED_TS,
                )
            )

            cp = custom_mod.CustomProvider(
                display_name="Fixture OpenAI Relay",
                base_url="https://relay.example.invalid/v1",
                api_key="relay-fixture-token-0001",
                discovery_format="openai",
                image_max_workers=2,
                created_at=_FIXED_TS,
                updated_at=_FIXED_TS,
            )
            session.add(cp)
            await session.flush()

            session.add(
                custom_mod.CustomProviderModel(
                    provider_id=cp.id,
                    model_id="fixture-chat-v1",
                    display_name="Fixture Chat v1",
                    is_default=True,
                    is_enabled=True,
                    endpoint="text",
                    multiplier=1.0,
                    created_at=_FIXED_TS,
                    updated_at=_FIXED_TS,
                )
            )

            agent_creds = [
                agent_cred_mod.AgentAnthropicCredential(
                    user_id="default",
                    preset_id="anthropic",
                    display_name="Fixture Primary Claude",
                    base_url="https://anthropic.example.invalid",
                    api_key="anth-fixture-token-0001",
                    model="claude-sonnet-4-6",
                    haiku_model="claude-haiku-4-5",
                    sonnet_model="claude-sonnet-4-6",
                    opus_model="claude-opus-4-6",
                    subagent_model=None,
                    is_active=True,
                    multiplier=1.0,
                    tier_bindings={"sonnet": "claude-sonnet-4-6"},
                    created_at=_FIXED_TS,
                    updated_at=_FIXED_TS,
                ),
                agent_cred_mod.AgentAnthropicCredential(
                    user_id="default",
                    preset_id="ark-coding-plan",
                    display_name="Fixture Ark Coding Plan",
                    base_url="https://ark.example.invalid/anthropic",
                    api_key="anth-fixture-token-0002",
                    model="doubao-seed-code",
                    haiku_model=None,
                    sonnet_model=None,
                    opus_model=None,
                    subagent_model=None,
                    is_active=False,
                    multiplier=0.5,
                    tier_bindings=None,
                    created_at=_FIXED_TS,
                    updated_at=_FIXED_TS,
                ),
            ]
            session.add_all(agent_creds)
            await session.flush()

            deleted_agent_cred = agent_cred_mod.AgentAnthropicCredential(
                user_id="default",
                preset_id="anthropic",
                display_name="Deleted Agent Credential",
                base_url="https://deleted.example.invalid",
                api_key="anth-fixture-deleted-0003",
                model="claude-sonnet-4-6",
                is_active=False,
                multiplier=1.0,
                created_at=_FIXED_TS,
                updated_at=_FIXED_TS,
            )
            session.add(deleted_agent_cred)
            await session.flush()
            await session.delete(deleted_agent_cred)
            await session.flush()

            session.add(
                config_mod.SystemSetting(
                    key="agent_default_credential_id",
                    value="1",
                    updated_at=_FIXED_TS,
                )
            )

            session.add(
                task_mod.GenerationBatch(
                    batch_id="batch-v040-001",
                    project_name=_PROJECT_NAME,
                    operation="generate_storyboard",
                    requested_json='["E1S1"]',
                    blocked_json="[]",
                    source="webui",
                    created_at=_FIXED_TS,
                    user_id="default",
                )
            )
            await session.flush()
            session.add(
                task_mod.Task(
                    task_id="task-v040-001",
                    project_name=_PROJECT_NAME,
                    task_type="storyboard",
                    media_type="image",
                    resource_id="E1S1",
                    resource_type="storyboards",
                    script_file="scripts/episode_1.json",
                    payload_json='{"unit_id": "E1S1"}',
                    status="completed",
                    result_json='{"output_path": "storyboards/scene_E1S1.png"}',
                    source="webui",
                    queued_at=_FIXED_TS,
                    started_at=_FIXED_TS,
                    finished_at=_FIXED_TS,
                    updated_at=_FIXED_TS,
                    user_id="default",
                    provider_id="ark-agent-plan",
                    provider_endpoint="t2i",
                    batch_id="batch-v040-001",
                )
            )
            await session.flush()
            session.add(
                task_mod.BatchTask(
                    batch_id="batch-v040-001",
                    task_id="task-v040-001",
                    unit_id="E1S1",
                    deduped=False,
                )
            )

            session.add_all(
                [
                    session_mod.AgentSession(
                        id="sess-v040-backfill",
                        sdk_session_id="sdk-v040-backfill",
                        project_name=_PROJECT_NAME,
                        title="",
                        status="idle",
                        created_at=_FIXED_TS,
                        updated_at=_FIXED_TS,
                        user_id="default",
                        credential_id=1,
                        model="claude-sonnet-4-6",
                        reasoning_effort="medium",
                        context_usage_json='{"input_tokens": 1200, "output_tokens": 340}',
                    ),
                    session_mod.AgentSession(
                        id="sess-v040-logged",
                        sdk_session_id="sdk-v040-logged",
                        project_name=_PROJECT_NAME,
                        title="Existing Logged Session",
                        status="idle",
                        created_at=_FIXED_TS,
                        updated_at=_FIXED_TS,
                        user_id="default",
                        credential_id=2,
                        model="doubao-seed-code",
                    ),
                ]
            )

            session.add_all(
                [
                    session_event_mod.AgentSessionEventLogEntry(
                        session_id="sdk-v040-logged",
                        seq=0,
                        entry_type="user",
                        payload={
                            "type": "user",
                            "content": [{"type": "text", "text": "Check episode 1 storyboard status."}],
                            "uuid": "msg-logged-u1",
                            "timestamp": "2026-12-01T12:00:00+00:00",
                        },
                        user_id="default",
                        created_at=_FIXED_TS,
                        updated_at=_FIXED_TS,
                    ),
                    session_event_mod.AgentSessionEventLogEntry(
                        session_id="sdk-v040-logged",
                        seq=1,
                        entry_type="assistant",
                        payload={
                            "type": "assistant",
                            "content": [{"type": "text", "text": "Episode 1 storyboard E1S1 is ready."}],
                            "message_id": "resp-logged-a1",
                            "uuid": "msg-logged-a1",
                            "timestamp": "2026-12-01T12:00:00+00:00",
                        },
                        user_id="default",
                        created_at=_FIXED_TS,
                        updated_at=_FIXED_TS,
                    ),
                ]
            )
            await session.commit()

        db_store = store_mod.DbSessionStore(sessions, user_id="default")
        await db_store.append(
            {"project_key": _PROJECT_KEY, "session_id": "sdk-v040-backfill"},
            [
                {
                    "type": "user",
                    "uuid": "msg-bf-u1",
                    "parentUuid": None,
                    "timestamp": "2026-12-01T12:00:00+00:00",
                    "message": {"role": "user", "content": "Plan episode 1 harbor opening scene."},
                },
                {
                    "type": "assistant",
                    "uuid": "msg-bf-a1",
                    "parentUuid": "msg-bf-u1",
                    "timestamp": "2026-12-01T12:00:00+00:00",
                    "message": {
                        "id": "resp-bf-1",
                        "role": "assistant",
                        "content": [
                            {"type": "text", "text": "Delegating shot breakdown to helper agent."},
                            {
                                "type": "tool_use",
                                "id": "toolu_sub_01",
                                "name": "Agent",
                                "input": {"description": "Outline harbor opening shots"},
                            },
                        ],
                    },
                },
                {
                    "type": "user",
                    "uuid": "msg-bf-u2",
                    "parentUuid": "msg-bf-a1",
                    "timestamp": "2026-12-01T12:00:00+00:00",
                    "toolUseResult": {"agentId": "sub-1"},
                    "message": {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "toolu_sub_01",
                                "content": "Prepared 1 opening shot at the harbor pier.",
                            }
                        ],
                    },
                },
                {
                    "type": "assistant",
                    "uuid": "msg-bf-a2",
                    "parentUuid": "msg-bf-u2",
                    "timestamp": "2026-12-01T12:00:00+00:00",
                    "message": {
                        "id": "resp-bf-2",
                        "role": "assistant",
                        "content": [{"type": "text", "text": "Episode 1 harbor opening plan is complete."}],
                    },
                },
            ],
        )
        await db_store.append(
            {
                "project_key": _PROJECT_KEY,
                "session_id": "sdk-v040-backfill",
                "subpath": "subagents/agent-sub-1",
            },
            [
                {
                    "type": "user",
                    "uuid": "msg-sub-u1",
                    "parentUuid": None,
                    "isSidechain": True,
                    "agentId": "sub-1",
                    "timestamp": "2026-12-01T12:00:00+00:00",
                    "message": {"role": "user", "content": "Draft opening harbor shot details."},
                },
                {
                    "type": "assistant",
                    "uuid": "msg-sub-a1",
                    "parentUuid": "msg-sub-u1",
                    "isSidechain": True,
                    "agentId": "sub-1",
                    "timestamp": "2026-12-01T12:00:00+00:00",
                    "message": {
                        "id": "resp-sub-1",
                        "role": "assistant",
                        "content": [{"type": "text", "text": "Shot E1S1: Lin stands by the dawn harbor pier."}],
                    },
                },
            ],
        )
        await db_store.append(
            {"project_key": _PROJECT_KEY, "session_id": "sdk-v040-logged"},
            [
                {
                    "type": "user",
                    "uuid": "msg-logged-u1",
                    "parentUuid": None,
                    "timestamp": "2026-12-01T12:00:00+00:00",
                    "message": {"role": "user", "content": "Check episode 1 storyboard status."},
                },
                {
                    "type": "assistant",
                    "uuid": "msg-logged-a1",
                    "parentUuid": "msg-logged-u1",
                    "timestamp": "2026-12-01T12:00:00+00:00",
                    "message": {
                        "id": "resp-logged-a1",
                        "role": "assistant",
                        "content": [{"type": "text", "text": "Episode 1 storyboard E1S1 is ready."}],
                    },
                },
            ],
        )

        async with sessions() as session:
            usage_repo = usage_repo_mod.UsageRepository(session)
            await usage_repo.record_agent_turn(
                project_name=_PROJECT_NAME,
                session_id="sess-v040-backfill",
                prompt="Plan episode 1 harbor opening scene.",
                user_id="default",
                provider="agent-1",
                pricing=tiers_mod.AgentPricing(credential_id=1, multiplier=1.0),
                status=providers_mod.CallStatus.SUCCESS,
                calls=[
                    usage_repo_mod.AgentModelCall(
                        model="claude-sonnet-4-6",
                        requests=(
                            metering_mod.Usage(
                                quantities=metering_mod.token_usage(input_tokens=1200, output_tokens=340)
                            ),
                        ),
                        input_tokens=1200,
                        output_tokens=340,
                        cache_read_tokens=0,
                        cache_write_5m_tokens=0,
                        cache_write_1h_tokens=0,
                    )
                ],
            )
            await usage_repo.record_agent_turn(
                project_name=_PROJECT_NAME,
                session_id="sess-v040-backfill",
                prompt="Draft opening harbor shot details.",
                user_id="default",
                provider="agent-5",
                pricing=tiers_mod.AgentPricing(credential_id=5, multiplier=1.0),
                status=providers_mod.CallStatus.SUCCESS,
                calls=[
                    usage_repo_mod.AgentModelCall(
                        model="claude-haiku-4-5",
                        requests=(
                            metering_mod.Usage(
                                quantities=metering_mod.token_usage(input_tokens=400, output_tokens=120)
                            ),
                        ),
                        input_tokens=400,
                        output_tokens=120,
                        cache_read_tokens=0,
                        cache_write_5m_tokens=0,
                        cache_write_1h_tokens=0,
                    )
                ],
            )

            call3_id = await usage_repo.start_call(
                project_name=_PROJECT_NAME,
                call_type="image",
                model="doubao-seedream-5.5",
                prompt="Wide shot of Lin standing on the misty stone harbor pier at dawn",
                provider="ark-agent-plan",
                user_id="default",
                segment_id="E1S1",
                task_id="task-v040-001",
            )
            await usage_repo.finish_call(
                call3_id,
                status=providers_mod.CallStatus.SUCCESS,
                settlement=usage_repo_mod.SettlementInput(
                    usage=(metering_mod.Usage(quantities={"output_images": 1}),),
                ),
                output_path="storyboards/scene_E1S1.png",
            )

            call4_id = await usage_repo.start_call(
                project_name=_PROJECT_NAME,
                call_type="image",
                model="gemini-3.1-flash-image",
                prompt="Medium shot of Chen lifting a lantern at the harbor pier",
                provider="gemini-aistudio",
                user_id="default",
                segment_id="E2S1",
            )
            await usage_repo.finish_call(
                call4_id,
                status=providers_mod.CallStatus.SUCCESS,
                settlement=usage_repo_mod.SettlementInput(
                    usage=(metering_mod.Usage(quantities={"output_images": 1}),),
                ),
                output_path="storyboards/scene_E2S1.png",
            )

            has_media = await usage_repo.has_media_calls(_PROJECT_NAME)
            segment_costs = await usage_repo.get_actual_costs_by_segment(_PROJECT_NAME)
            if not has_media:
                raise RuntimeError("v0.40.0 UsageRepository.has_media_calls('golden-v040') returned False")
            if segment_costs.get("E2S1", {}).get("image", {}).get("USD", 0.0) <= 0:
                raise RuntimeError(f"Expected positive E2S1 USD cost, got {segment_costs}")
            project_key = usage_repo_mod.PROJECT_LEVEL_SEGMENT_KEY
            if segment_costs.get(project_key, {}).get("text", {}).get("USD", 0.0) <= 0:
                raise RuntimeError(f"Expected positive project-level text USD cost, got {segment_costs}")
            ark_call = await usage_repo.get_record(call3_id)
            if ark_call is None or ark_call["status"] != "success" or ark_call["cost_amount"] != 0.0:
                raise RuntimeError(f"Unexpected ark-agent-plan call record: {ark_call}")

            revision = (await session.execute(sa.text("SELECT version_num FROM alembic_version"))).scalar_one()
            return {
                "alembic_version": revision,
                "has_media_calls": has_media,
                "actual_costs_by_segment": {
                    ("__project__" if k == project_key else k): v for k, v in segment_costs.items()
                },
            }
    finally:
        await engine.dispose()


def _pack_project_dir(project_dir: Path, zip_path: Path) -> None:
    manifest = json.loads((project_dir / ".arcreel_profile_manifest.json").read_text(encoding="utf-8"))
    entries = manifest.get("entries") or {}
    if not entries:
        raise RuntimeError(".arcreel_profile_manifest.json has no entries")

    _compact_sqlite(project_dir / "versions" / "history.sqlite3")

    archived: set[str] = set()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for file_path in sorted(project_dir.rglob("*")):
            if not file_path.is_file():
                continue
            if file_path.name.endswith((".lock", "-wal", "-shm", "-journal")):
                continue
            rel = file_path.relative_to(project_dir).as_posix()
            zf.write(file_path, rel)
            archived.add(rel)

    missing = [rel for rel in entries if rel not in archived]
    if missing:
        raise RuntimeError(f"{zip_path.name} missing profile manifest files: {missing}")

    with zipfile.ZipFile(zip_path) as zf:
        for rel, meta in entries.items():
            blob = zf.read(rel)
            if len(blob) != meta["size"] or hashlib.sha256(blob).hexdigest() != meta["sha256"]:
                raise RuntimeError(f"Profile entry mismatch in {zip_path.name} for {rel}")


def _generate_prompt_archives(output_dir: Path, work_dir: Path) -> None:
    """Exercise the four formal v22 skeletons through the released full export."""
    pm = importlib.import_module("lib.project.project_manager").ProjectManager(work_dir)
    archive = importlib.import_module("server.services.project.project_archive").ProjectArchiveService(pm)
    create_episode = importlib.import_module("lib.episode.episode_management").create_episode
    for mode, kind, key in (
        ("drama", "scenes", "scene"),
        ("narration", "segments", "segment"),
        ("ad", "shots", "shot"),
        ("reference_video", "video_units", "unit"),
    ):
        name = f"prompt-{key}"
        reference = kind == "video_units"
        content = "drama" if reference else mode
        pm.create_project(name, content_mode=content)
        pm.create_project_metadata(
            name,
            "Harbor",
            "Anime",
            content,
            extras={"generation_mode": "reference_video" if reference else "storyboard"},
            brief="Harbor" if mode == "ad" else None,
        )
        if mode != "ad":
            create_episode(pm, name, title="Harbor", source_text="Lantern")
        pm.add_character(name, "Lin", "Sailor")
        if reference:
            item = {"unit_id": "E1U1", "text": "Harbor\n@[Lin]：{Wait here}", "source_text": "Lantern"}
        else:
            item = {
                f"{key}_id": "E1S01",
                f"characters_in_{key}": ["Lin"],
                "image_prompt": {
                    "scene": "@[Lin] at dusk",
                    "composition": {"shot_type": "Close-up", "lighting": "Warm", "ambiance": "Calm"},
                },
                "video_prompt": {"action": "Wave", "camera_motion": "Pan Left", "ambiance_audio": "Wind"},
            }
            if mode == "drama":
                item.update(
                    source_text="Lantern", utterances=[{"kind": "dialogue", "speaker": "Lin", "text": "Wait here"}]
                )
            else:
                item["video_prompt"]["dialogue"] = [{"speaker": "Lin", "line": "Wait here"}]
                if mode == "ad":
                    item.update(section="hook", voiceover_text="", products_in_shot=[])
                else:
                    item.update(novel_text="Wait here")
        item["duration_seconds"] = 5
        script = {"episode": 1, "title": "Harbor", "content_mode": content, kind: [item]}
        if mode == "drama":
            # The old text editor seeded the field with the entire rendered model request.
            # Runs inside a v0.40.0 checkout whose render_storyboard_video_prompt accepts `item` as the 2nd arg.
            render: Any = importlib.import_module("lib.prompts.prompt_utils").render_storyboard_video_prompt
            text = render(
                item["video_prompt"], item, content_mode="drama", voice_characters={"Lin": {"voice_style": "Soft"}}
            )
            script[kind].append({**item, "scene_id": "E1S02", "video_prompt": text, "image_prompt": "Hand edit"})
        pm.save_script(name, script, "episode_1.json")
        path, _ = archive.export_project(name, scope="full")
        shutil.move(path, output_dir / f"{name}-v22.zip")


def _generate_planning_archive(output_dir: Path, work_dir: Path) -> None:
    """Build a reference-video project with a pending edit, a plan only and a confirmed plan."""
    pm = importlib.import_module("lib.project.project_manager").ProjectManager(work_dir)
    create_episode = importlib.import_module("lib.episode.episode_management").create_episode
    review = importlib.import_module("lib.script.script_review")
    edit = importlib.import_module("lib.edit_timeline")
    name = "planning"
    root = pm.create_project(name, content_mode="drama")
    pm.create_project_metadata(name, "Planning", "Anime", "drama", extras={"generation_mode": "reference_video"})
    for number in (1, 2, 3):
        title = f"Harbor {number}"
        create_episode(pm, name, title=title, source_text=f"Lantern {number}")
        unit_id = pm.reserve_item_ids(name, number, "video_units", 4)[-1]
        unit = {"unit_id": unit_id, "text": "First draft", "duration_seconds": 5}
        plan = {"units": [unit]}
        review.write_script_plan(root, number, plan)
        if number == 2:
            continue
        fingerprint = review.content_fingerprint_of_data(plan)
        script = {"episode": number, "title": title, "content_mode": "drama", "video_units": [unit]}
        pm.save_script(name, script, f"episode_{number}.json")
        pm.update_project(
            name, lambda p, n=number, fp=fingerprint: review.apply_confirmation(p, n, fp, _FIXED_TS.isoformat())
        )
        if number == 1:
            pm.update_script_locked(name, "episode_1.json", lambda s: s["video_units"][0].update(text="Hand edit"))
            unit["unit_id"] = pm.reserve_item_ids(name, number, "video_units", 3)[-1]
            unit["text"] = "Pending changes"
            review.write_script_plan(root, number, plan)

    asyncio.run(
        edit.EditTimelineService(pm).create_from_script(
            name, episode=1, name="Cut", author=edit.RevisionAuthor(kind="creator", user_id="u1")
        )
    )
    archive = importlib.import_module("server.services.project.project_archive").ProjectArchiveService(pm)
    path, _ = archive.export_project(name, scope="full")
    shutil.move(path, output_dir / "planning-v22.zip")


def _generate_project_archives(output_dir: Path, work_dir: Path) -> dict[str, Any]:
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    os.environ["ARCREEL_DATA_DIR"] = str(work_dir)
    os.environ["ARCREEL_PROFILE_DIR"] = str(Path.cwd() / "agent_runtime_profile")

    pm_mod = importlib.import_module("lib.project.project_manager")
    vm_mod = importlib.import_module("lib.artifacts.version_manager")
    narration_mod = importlib.import_module("lib.speech.narration_delivery")
    manifest_mod = importlib.import_module("lib.artifacts.artifact_manifest")
    reg_mod = importlib.import_module("lib.artifacts.artifact_registration")
    archive_mod = importlib.import_module("server.services.project.project_archive")
    ep_del_mod = importlib.import_module("lib.episode.episode_deletion")

    pm = pm_mod.ProjectManager(work_dir)
    project_dir = pm.create_project(_PROJECT_NAME, content_mode="narration")
    pm.create_project_metadata(
        _PROJECT_NAME,
        title="Golden v0.40.0 Fixture",
        style="Clean anime cel shading",
        content_mode="narration",
        aspect_ratio="9:16",
        default_duration=5,
    )

    media_blobs: dict[str, bytes] = {
        "style_reference.png": _make_png((20, 35, 60)),
        "characters/Lin.png": _make_png((40, 80, 140)),
        "characters/refs/Lin.png": _make_png((50, 95, 160)),
        "characters/refs_audio/Lin.wav": _make_wav(16, 1200),
        "characters/Chen.png": _make_png((150, 90, 40)),
        "characters/refs/Chen.png": _make_png((170, 110, 55)),
        "scenes/Harbor.png": _make_png((30, 120, 130)),
        "storyboards/scene_E1S1.png": _make_png((70, 100, 150)),
        "storyboards/scene_E2S1.png": _make_png((160, 110, 60)),
        "audio/segment_E1S1.wav": _make_wav(24, 1800),
        "audio/segment_E2S1.wav": _make_wav(20, 1500),
        "videos/scene_E1S1.mp4": _make_mp4("0x1e293b"),
    }
    audio_e1s1_v1_blob = _make_wav(12, 900)

    for rel, blob in media_blobs.items():
        target = project_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)

    ffprobe_summary: dict[str, Any] = {}
    for sample_rel, codec_type in (
        ("videos/scene_E1S1.mp4", "video"),
        ("audio/segment_E1S1.wav", "audio"),
        ("storyboards/scene_E1S1.png", "video"),
    ):
        ffprobe_summary[sample_rel] = _verify_media_with_ffprobe(project_dir / sample_rel, codec_type)

    (project_dir / "source").mkdir(parents=True, exist_ok=True)
    (project_dir / "source/episode_1.txt").write_text(
        "Dawn mist drifts over the stone harbor as Lin checks the brass compass.\n",
        encoding="utf-8",
    )
    (project_dir / "source/episode_2.txt").write_text(
        "Chen lights the dockside lantern and points toward the departing ferry.\n",
        encoding="utf-8",
    )

    def _populate_project(data: dict[str, Any]) -> None:
        data["narration_delivery"] = "use_tts"
        data["audio_backend"] = "dashscope/qwen3-tts-flash"
        data["narration_voice"] = "fixture-voice-clear"
        data["narration_speed"] = 1.0
        data["default_duration"] = 5
        data["generation_mode"] = "storyboard"
        data["grid_storyboard"] = False
        data["style_image"] = "style_reference.png"
        data["characters"] = {
            "Lin": {
                "description": "Young navigator in a dark navy coat",
                "character_sheet": "characters/Lin.png",
                "voice_style": "",
                "reference_image": "characters/refs/Lin.png",
                "reference_audio": "characters/refs_audio/Lin.wav",
                "voice_notice_dismissed_at": "",
                "aliases": [],
                "derivatives": {},
            },
            "Chen": {
                "description": "Harbor mechanic carrying a lantern",
                "character_sheet": "characters/Chen.png",
                "voice_style": "",
                "reference_image": "characters/refs/Chen.png",
                "reference_audio": "",
                "voice_notice_dismissed_at": "",
                "aliases": [],
                "derivatives": {},
            },
        }
        data["scenes"] = {
            "Harbor": {
                "description": "Quiet stone pier at first light with gentle mist",
                "scene_sheet": "scenes/Harbor.png",
                "aliases": [],
            }
        }
        data["episodes"] = [
            {
                "episode": 1,
                "source_origin": "none",
                "title": "First Light at the Pier",
                "script_file": "scripts/episode_1.json",
                "item_id_high_water": 1,
            },
            {
                "episode": 2,
                "source_origin": "none",
                "title": "Lantern by the Ferry",
                "script_file": "scripts/episode_2.json",
                "item_id_high_water": 1,
            },
        ]
        data["episode_id_high_water"] = 2

    pm.update_project(_PROJECT_NAME, _populate_project)

    ep1 = {
        "episode": 1,
        "title": "First Light at the Pier",
        "content_mode": "narration",
        "segments": [
            {
                "segment_id": "E1S1",
                "duration_seconds": 5,
                "novel_text": "Dawn mist drifts across the harbor pier.",
                "characters_in_segment": ["Lin"],
                "scenes": ["Harbor"],
                "props": [],
                "image_prompt": "Wide shot of Lin standing on the misty stone harbor pier at dawn",
                "video_prompt": {
                    "action": "Lin lifts the brass compass as harbor mist drifts past",
                    "camera_motion": "Push In",
                    "ambiance_audio": "Gentle harbor waves and distant gulls",
                },
                "generated_assets": {
                    "storyboard_image": "storyboards/scene_E1S1.png",
                    "video_clip": "videos/scene_E1S1.mp4",
                    "narration_audio": "audio/segment_E1S1.wav",
                    "status": "completed",
                },
            }
        ],
    }
    ep2 = {
        "episode": 2,
        "title": "Lantern by the Ferry",
        "content_mode": "narration",
        "segments": [
            {
                "segment_id": "E2S1",
                "duration_seconds": 5,
                "novel_text": "A warm lantern glows beside the departing ferry.",
                "characters_in_segment": ["Chen"],
                "scenes": ["Harbor"],
                "props": [],
                "image_prompt": "Medium shot of Chen lifting a lantern at the harbor pier",
                "video_prompt": {
                    "action": "Chen raises the lantern while signaling the departing ferry",
                    "camera_motion": "Pan Right",
                    "ambiance_audio": "Low ferry horn and gentle water lapping",
                },
                "generated_assets": {
                    "storyboard_image": "storyboards/scene_E2S1.png",
                    "narration_audio": "audio/segment_E2S1.wav",
                    "status": "completed",
                },
            }
        ],
    }
    pm.save_script(_PROJECT_NAME, ep1, "episode_1.json")
    pm.save_script(_PROJECT_NAME, ep2, "episode_2.json")

    vm = vm_mod.VersionManager(project_dir)
    vm.commit_installed_version(
        "characters", "Lin", "Young navigator in a dark navy coat", current_file=project_dir / "characters/Lin.png"
    )
    vm.commit_installed_version(
        "characters", "Chen", "Harbor mechanic carrying a lantern", current_file=project_dir / "characters/Chen.png"
    )
    vm.commit_installed_version(
        "scenes",
        "Harbor",
        "Quiet stone pier at first light with gentle mist",
        current_file=project_dir / "scenes/Harbor.png",
    )
    vm.commit_installed_version(
        "storyboards",
        "E1S1",
        "Wide shot of Lin standing on the misty stone harbor pier at dawn",
        current_file=project_dir / "storyboards/scene_E1S1.png",
    )
    vm.commit_installed_version(
        "storyboards",
        "E2S1",
        "Medium shot of Chen lifting a lantern at the harbor pier",
        current_file=project_dir / "storyboards/scene_E2S1.png",
    )

    artifact_key = manifest_mod.ArtifactKey
    e1_audio_basis = narration_mod.build_narration_audio_basis_from_canonical_text(
        "Dawn mist drifts across the harbor pier."
    )
    e2_audio_basis = narration_mod.build_narration_audio_basis_from_canonical_text(
        "A warm lantern glows beside the departing ferry."
    )

    def _tts_meta(episode: int, basis: Any, script_file: str) -> dict[str, Any]:
        return {
            "tts_provider_id": "dashscope",
            "tts_model_id": "qwen3-tts-flash",
            "tts_voice": "fixture-voice-clear",
            "tts_speed": 1.0,
            "tts_basis_digest": basis.digest,
            "artifact_episode": episode,
            "artifact_audio_basis": {
                "kind": basis.kind,
                "kind_version": basis.kind_version,
                "digest": basis.digest,
            },
            "tts_actual_duration_seconds": 4.0,
            "execution_script_file": script_file,
        }

    e1s1_audio_path = project_dir / "audio/segment_E1S1.wav"
    e1s1_audio_path.write_bytes(audio_e1s1_v1_blob)
    vm.commit_installed_version(
        "audio",
        "E1S1",
        "Dawn mist drifts across the harbor pier.",
        current_file=e1s1_audio_path,
        **_tts_meta(1, e1_audio_basis, "scripts/episode_1.json"),
    )
    e1s1_audio_path.write_bytes(media_blobs["audio/segment_E1S1.wav"])
    vm.commit_installed_version(
        "audio",
        "E1S1",
        "Dawn mist drifts across the harbor pier.",
        current_file=e1s1_audio_path,
        **_tts_meta(1, e1_audio_basis, "scripts/episode_1.json"),
    )
    vm.commit_installed_version(
        "audio",
        "E2S1",
        "A warm lantern glows beside the departing ferry.",
        current_file=project_dir / "audio/segment_E2S1.wav",
        **_tts_meta(2, e2_audio_basis, "scripts/episode_2.json"),
    )
    vm.commit_installed_version(
        "videos",
        "E1S1",
        "",
        current_file=project_dir / "videos/scene_E1S1.mp4",
        source="manual_upload",
    )

    for key in (
        artifact_key.asset_sheet("character", "Lin"),
        artifact_key.asset_sheet("character", "Chen"),
        artifact_key.asset_sheet("scene", "Harbor"),
        artifact_key.episode_storyboard(1, "E1S1"),
        artifact_key.episode_audio(1, "E1S1"),
        artifact_key.episode_video(1, "E1S1"),
        artifact_key.episode_storyboard(2, "E2S1"),
        artifact_key.episode_audio(2, "E2S1"),
    ):
        reg_mod.register_current_artifact(project_dir, key)

    _pack_project_dir(project_dir, output_dir / "project-dir-v22.zip")

    export_service = archive_mod.ProjectArchiveService(pm)
    exported_path, _download_name = export_service.export_project(_PROJECT_NAME, scope="full")
    try:
        shutil.copy2(exported_path, output_dir / "export-full-v22.zip")
    finally:
        Path(exported_path).unlink(missing_ok=True)

    pm.delete_asset(_PROJECT_NAME, "characters", "Chen")
    del_res = ep_del_mod.delete_episode(pm, _PROJECT_NAME, 2)
    if isinstance(del_res, ep_del_mod.EpisodeDeletionConfirmationRequired):
        del_res = ep_del_mod.delete_episode(pm, _PROJECT_NAME, 2, revision=del_res.impact.revision)
    if not isinstance(del_res, ep_del_mod.EpisodeDeletionResult):
        raise RuntimeError(f"delete_episode did not complete: {del_res!r}")
    after_trash = json.loads((project_dir / "project.json").read_text(encoding="utf-8"))
    if "Chen" in after_trash.get("characters", {}) or [e["episode"] for e in after_trash.get("episodes", [])] != [1]:
        raise RuntimeError(f"Unexpected post-trash project.json state: {after_trash}")

    _pack_project_dir(project_dir, output_dir / "project-trash-v22.zip")

    _generate_planning_archive(output_dir, work_dir)
    _generate_prompt_archives(output_dir, work_dir)
    return {"ffprobe": ffprobe_summary}


def _dump_postgres_sql(
    output_sql: Path,
    *,
    pg_dump_docker_container: str | None,
    pg_user: str,
    pg_db: str,
    pg_url: str,
) -> None:
    if pg_dump_docker_container:
        cmd = [
            "docker",
            "exec",
            pg_dump_docker_container,
            "pg_dump",
            "-U",
            pg_user,
            "-d",
            pg_db,
            "--no-owner",
            "--no-privileges",
            "--inserts",
        ]
    else:
        libpq_url = pg_url.replace("postgresql+asyncpg://", "postgresql://")
        cmd = ["pg_dump", libpq_url, "--no-owner", "--no-privileges", "--inserts"]

    raw_sql = subprocess.check_output(cmd, text=True)
    cleaned_lines: list[str] = []
    for line in raw_sql.splitlines():
        stripped = line.strip()
        if stripped.startswith("\\"):
            continue
        if stripped.startswith("SELECT pg_catalog.set_config('search_path'"):
            continue
        cleaned_lines.append(line)
    output_sql.write_text("\n".join(cleaned_lines).strip() + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate ArcReel v0.40.0 golden upgrade fixtures.")
    parser.add_argument("--output-dir", required=True, help="Directory to write generated v0.40.0 fixtures.")
    parser.add_argument("--postgres-url", default=None, help="Optional postgresql+asyncpg:// URL for PG baseline.")
    parser.add_argument("--pg-dump-docker-container", default=None, help="Optional Docker container running Postgres.")
    parser.add_argument("--pg-user", default="arcreel", help="PostgreSQL username for docker exec pg_dump.")
    parser.add_argument("--pg-db", default="arcreel_v040", help="PostgreSQL database name for docker exec pg_dump.")
    args = parser.parse_args()

    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    os.environ["ARCREEL_PROFILE_DIR"] = str(Path.cwd() / "agent_runtime_profile")

    with tempfile.TemporaryDirectory(prefix="arcreel-v040-gen-") as td:
        work_dir = Path(td)
        sqlite_path = work_dir / "arcreel.db"
        sqlite_info = asyncio.run(_seed_v040_database(f"sqlite+aiosqlite:///{sqlite_path}", work_dir / "sqlite-data"))
        _compact_sqlite(sqlite_path)
        shutil.copy2(sqlite_path, output_dir / "arcreel.db")

        pg_info = None
        if args.postgres_url:
            pg_info = asyncio.run(_seed_v040_database(args.postgres_url, work_dir / "pg-data"))
            _dump_postgres_sql(
                output_dir / "arcreel_postgres.sql",
                pg_dump_docker_container=args.pg_dump_docker_container,
                pg_user=args.pg_user,
                pg_db=args.pg_db,
                pg_url=args.postgres_url,
            )

        proj_info = _generate_project_archives(output_dir, work_dir / "project-data")

    summary: dict[str, Any] = {
        "sqlite": sqlite_info,
        "postgres": pg_info,
        "project": proj_info,
        "files": {},
    }
    for fname in (
        "arcreel.db",
        "arcreel_postgres.sql",
        "project-dir-v22.zip",
        "export-full-v22.zip",
        "project-trash-v22.zip",
        "planning-v22.zip",
        *(f"prompt-{key}-v22.zip" for key in ("scene", "segment", "shot", "unit")),
    ):
        fpath = output_dir / fname
        if fpath.exists():
            data = fpath.read_bytes()
            summary["files"][fname] = {
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
