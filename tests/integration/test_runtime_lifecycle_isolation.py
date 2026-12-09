"""Dual-data-root in-process isolation and cold-start perf harness verification.

Verifies all 9 refactored lifecycle-owned containers produce zero cross-read leakage
when switching between two separate data roots in the same process, and confirms
``scripts/perf/harness.py::clear_caches()`` truly drops file-digest caches to cold state.
"""

import asyncio
import logging
import os
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from arcreel_catalog_core import CatalogEntry, TextFacts
from lib import app_version
from lib.catalog import official_sync
from lib.catalog import query as catalog
from lib.infra import app_data_dir, content_digest, env_init, ffmpeg
from lib.infra.data_root_layout import DataRootLayout
from scripts.perf import harness as perf_harness
from server.http import auth
from server.runtime_scope import bind_server_runtime
from server.services.tasks import generation_context
from tests.catalog_support import catalog_of


def _aged_file(path: Path, payload: bytes) -> Path:
    path.write_bytes(payload)
    aged_ns = time.time_ns() - 3600 * 1_000_000_000
    os.utime(path, ns=(aged_ns, aged_ns))
    return path


def test_dual_data_root_switching_has_zero_cross_read_leakage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Switching between Root A and Root B in one process leaks zero state across all 9 containers."""
    monkeypatch.delenv("AUTH_TOKEN_SECRET", raising=False)
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)

    root_a = tmp_path / "root-a"
    root_b = tmp_path / "root-b"
    env_a = tmp_path / "a.env"
    env_a.write_text("ARCREEL_SCOPE_KEY=from-file-a\n", encoding="utf-8")
    monkeypatch.setenv("ARCREEL_SCOPE_KEY", "from-env")

    bins_a = tmp_path / "bins-a"
    bins_a.mkdir()
    (bins_a / "ffmpeg-a").touch()
    bins_b = tmp_path / "bins-b"
    bins_b.mkdir()

    pyproject_a = tmp_path / "pyproject-a.toml"
    pyproject_a.write_text('[project]\nname = "arcreel"\nversion = "1.1.0"\n', encoding="utf-8")
    pyproject_b = tmp_path / "pyproject-b.toml"
    pyproject_b.write_text('[project]\nname = "arcreel"\nversion = "2.2.0"\n', encoding="utf-8")

    entry_a = CatalogEntry(maker="acme", name="alpha", media_type="text", display_name="Alpha", facts=TextFacts())
    synced_a = catalog_of((entry_a,), {"agnes": ("acme/alpha",)})

    file_a = _aged_file(tmp_path / "media-a.bin", b"payload-a")
    key_hash = auth.hash_api_key("arc-scope-a-only")

    with bind_server_runtime(
        data_dir=root_a,
        app_version_store=app_version.AppVersionStore(pyproject_path=pyproject_a),
        ffmpeg_runtime=ffmpeg.FfmpegRuntime(
            binaries_dir=bins_a,
            run_version=lambda _exe: subprocess.CompletedProcess([], 0, b"ffmpeg version a\n"),
        ),
    ):
        assert app_data_dir.app_data_dir() == root_a.resolve()
        assert DataRootLayout.current().root == root_a.resolve()
        token_a = auth.create_token("alice")
        secret_a = auth.get_token_secret()
        assert auth.verify_token(token_a) is not None
        auth.get_auth_runtime().set_api_key_payload(key_hash, {"sub": "apikey:a", "via": "apikey"})
        assert auth.get_auth_runtime().get_api_key_payload(key_hash)[0] is True

        env_init.load_env_file(env_a)
        assert env_init.get_env_file_state().last_load.diverged_keys == ("ARCREEL_SCOPE_KEY",)

        catalog.install_synced_data(synced_a)
        assert catalog.synced_data() is synced_a
        official_sync.get_official_sync_state().set(official_sync.SyncStatus(datetime.now(UTC), "err-a"))
        assert official_sync.sync_status().last_error == "err-a"

        assert app_version.app_version() == "1.1.0"
        assert ffmpeg.ffmpeg_status().available is True
        assert ffmpeg.ffmpeg_status().version == "ffmpeg version a"

        backend_a = asyncio.run(
            generation_context.get_backend_cache().get_or_create(
                ("image", "openai", "m", None, None),
                lambda: _async_value("backend-a"),
            )
        )
        assert backend_a == "backend-a"

        digest_a = content_digest.sha256_file(file_a)
        assert content_digest.cached_file_digest(file_a.stat()) == digest_a

        # Switch to Root B nested inside the same process: zero leakage from Root A.
        with bind_server_runtime(
            data_dir=root_b,
            app_version_store=app_version.AppVersionStore(pyproject_path=pyproject_b),
            ffmpeg_runtime=ffmpeg.FfmpegRuntime(binaries_dir=bins_b),
        ):
            assert app_data_dir.app_data_dir() == root_b.resolve()
            assert DataRootLayout.current().root == root_b.resolve()

            secret_b = auth.get_token_secret()
            assert secret_b != secret_a
            assert auth.verify_token(token_a) is None
            token_b = auth.create_token("bob")
            assert auth.verify_token(token_b)["sub"] == "bob"
            assert auth.get_auth_runtime().get_api_key_payload(key_hash) == (False, None)

            caplog.clear()
            with caplog.at_level(logging.WARNING, logger=env_init.__name__):
                env_init.warn_if_env_diverges_from_file()
            assert [r for r in caplog.records if r.name == env_init.__name__] == []

            assert catalog.synced_data() is None
            assert official_sync.sync_status() == official_sync.SyncStatus()
            assert app_version.app_version() == "2.2.0"
            assert ffmpeg.ffmpeg_status().available is False

            backend_b = asyncio.run(
                generation_context.get_backend_cache().get_or_create(
                    ("image", "openai", "m", None, None),
                    lambda: _async_value("backend-b"),
                )
            )
            assert backend_b == "backend-b"
            assert content_digest.cached_file_digest(file_a.stat()) is None

        # Exiting Root B cleanly restores Root A's active containers.
        assert app_data_dir.app_data_dir() == root_a.resolve()
        assert auth.verify_token(token_a)["sub"] == "alice"
        assert catalog.synced_data() is synced_a
        assert app_version.app_version() == "1.1.0"
        assert content_digest.cached_file_digest(file_a.stat()) == digest_a


async def _async_value(value: str) -> str:
    return value


def test_perf_harness_clear_caches_forces_true_cold_digest_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``scripts/perf/harness.py::clear_caches()`` drops the digest cache so cold reads actually re-hash."""
    target = _aged_file(tmp_path / "clip.mp4", b"video-frame-bytes" * 64)
    hashes: list[int] = []
    original_digest_stream = content_digest.digest_stream

    def _counting_stream(read, *, collect_content: bool = False):
        result = original_digest_stream(read, collect_content=collect_content)
        hashes.append(result[1])
        return result

    monkeypatch.setattr(content_digest, "digest_stream", _counting_stream)

    # First read: cold miss (hashes once), second read: warm hit (no new hash).
    first = content_digest.sha256_file(target)
    second = content_digest.sha256_file(target)
    assert first == second
    assert len(hashes) == 1

    # Clearing caches via perf harness must drop the digest cache so next read is genuinely cold.
    perf_harness.clear_caches()
    assert content_digest.cached_file_digest(target.stat()) is None
    third = content_digest.sha256_file(target)
    assert third == first
    assert len(hashes) == 2

    # Subsequent warm read hits cache again.
    fourth = content_digest.sha256_file(target)
    assert fourth == first
    assert len(hashes) == 2


async def test_overlapping_async_scopes_out_of_order_exit_and_thread_offloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Interleaved tasks binding separate roots never cross-read (direct, to_thread, run_sync_transaction) or corrupt teardown."""
    from lib.artifacts.manifest_read_cache import get_manifest_read_cache
    from lib.infra.async_thread import run_sync_transaction
    from lib.project.project_manager import get_project_manager, get_project_manager_store
    from server.runtime_scope import ServerRuntimeScope

    monkeypatch.delenv("AUTH_TOKEN_SECRET", raising=False)
    outer_root = app_data_dir.app_data_dir()
    root_a = tmp_path / "overlap-a"
    root_b = tmp_path / "overlap-b"

    a_entered = asyncio.Event()
    b_entered = asyncio.Event()
    a_token_ready = asyncio.Event()
    a_exited = asyncio.Event()
    issued_tokens: dict[str, str] = {}

    async def _worker_a() -> tuple[Path, Path, Path, str]:
        with bind_server_runtime(data_dir=root_a) as scope_a:
            a_entered.set()
            await asyncio.wait_for(b_entered.wait(), timeout=5.0)
            direct = app_data_dir.app_data_dir()
            via_to_thread = await asyncio.to_thread(app_data_dir.app_data_dir)
            via_tx = await run_sync_transaction(app_data_dir.app_data_dir)
            token = auth.create_token("user-a")
            issued_tokens["a"] = token
            a_token_ready.set()
            verified_self = auth.verify_token(token)
            assert verified_self is not None
            assert verified_self["sub"] == "user-a"
            assert auth.get_auth_runtime() is scope_a.auth
            assert generation_context.get_backend_cache() is scope_a.backend_cache
            assert get_project_manager_store() is scope_a.lib.project_manager
            assert get_project_manager().data_root == root_a.resolve()
            assert get_manifest_read_cache() is scope_a.lib.manifest_read_cache
            return direct, via_to_thread, via_tx, token
        # Out-of-order exit: A exits BEFORE B.

    async def _worker_b() -> tuple[Path, Path, Path, str]:
        await asyncio.wait_for(a_entered.wait(), timeout=5.0)
        with bind_server_runtime(data_dir=root_b) as scope_b:
            b_entered.set()
            await asyncio.wait_for(a_token_ready.wait(), timeout=5.0)
            # While overlapping with A, B must reject A's token and verify only its own token.
            assert auth.verify_token(issued_tokens["a"]) is None
            await asyncio.wait_for(a_exited.wait(), timeout=5.0)
            # Even after A exited, B's binding across all 9 owners must remain completely intact.
            direct = app_data_dir.app_data_dir()
            via_to_thread = await asyncio.to_thread(app_data_dir.app_data_dir)
            via_tx = await run_sync_transaction(app_data_dir.app_data_dir)
            token = auth.create_token("user-b")
            verified_self = auth.verify_token(token)
            assert verified_self is not None
            assert verified_self["sub"] == "user-b"
            assert auth.verify_token(issued_tokens["a"]) is None
            assert auth.get_auth_runtime() is scope_b.auth
            assert generation_context.get_backend_cache() is scope_b.backend_cache
            assert get_project_manager_store() is scope_b.lib.project_manager
            assert get_project_manager().data_root == root_b.resolve()
            assert get_manifest_read_cache() is scope_b.lib.manifest_read_cache
            return direct, via_to_thread, via_tx, token

    async def _run_a() -> tuple[Path, Path, Path, str]:
        try:
            return await _worker_a()
        finally:
            a_exited.set()

    res_a, res_b = await asyncio.gather(_run_a(), _worker_b())
    assert res_a[:3] == (root_a.resolve(), root_a.resolve(), root_a.resolve())
    assert res_b[:3] == (root_b.resolve(), root_b.resolve(), root_b.resolve())
    assert res_a[3] != res_b[3]
    with bind_server_runtime(data_dir=root_a):
        assert auth.verify_token(res_a[3]) is not None
        assert auth.verify_token(res_b[3]) is None
    with bind_server_runtime(data_dir=root_b):
        assert auth.verify_token(res_b[3]) is not None
        assert auth.verify_token(res_a[3]) is None

    # After both overlapping scopes exit, the outer root is cleanly restored (never leaked to A or B).
    assert app_data_dir.app_data_dir() == outer_root
    assert ServerRuntimeScope.create(data_dir=root_a).lib.app_data_dir.resolve() == root_a.resolve()


async def test_raw_worker_thread_and_concurrent_asgi_apps_isolate_runtime_scopes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Raw worker threads using scope.bind() and two ASGI apps with attached scopes never cross-read."""
    import threading

    import httpx2
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    from server.runtime_scope import ServerRuntimeScope, attach_server_runtime

    monkeypatch.delenv("AUTH_TOKEN_SECRET", raising=False)
    root_a = tmp_path / "thread-a"
    root_b = tmp_path / "thread-b"
    scope_a = ServerRuntimeScope.create(data_dir=root_a)
    scope_b = ServerRuntimeScope.create(data_dir=root_b)

    # 1. Raw threading.Thread isolated from main thread's active scope.
    barrier = threading.Barrier(2)
    thread_observed: list[tuple[Path, object]] = []

    def _raw_worker() -> None:
        with scope_b.bind():
            barrier.wait(timeout=5.0)
            thread_observed.append((app_data_dir.app_data_dir(), auth.get_auth_runtime()))

    def _run_threaded_check() -> None:
        worker = threading.Thread(target=_raw_worker)
        worker.start()
        try:
            with scope_a.bind():
                barrier.wait(timeout=5.0)
                assert app_data_dir.app_data_dir() == root_a.resolve()
                assert auth.get_auth_runtime() is scope_a.auth
        finally:
            worker.join(timeout=5.0)

    await asyncio.to_thread(_run_threaded_check)
    assert thread_observed == [(root_b.resolve(), scope_b.auth)]

    # 2. Two independent ASGI apps with attached ServerRuntimeScope objects propagate per request task.
    def _make_app(scope: ServerRuntimeScope) -> Starlette:
        async def whoami(_request):
            resolved = await asyncio.to_thread(app_data_dir.app_data_dir)
            secret = await asyncio.to_thread(auth.get_token_secret)
            return JSONResponse({"root": str(resolved), "secret": secret})

        sub_app = Starlette(routes=[Route("/whoami", whoami)])
        attach_server_runtime(sub_app, scope)
        return sub_app

    app_a = _make_app(scope_a)
    app_b = _make_app(scope_b)

    async with (
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app_a), base_url="http://a") as client_a,
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app_b), base_url="http://b") as client_b,
    ):
        resp_a, resp_b = await asyncio.gather(client_a.get("/whoami"), client_b.get("/whoami"))
        assert resp_a.status_code == 200
        assert resp_b.status_code == 200
        body_a, body_b = resp_a.json(), resp_b.json()

    assert body_a["root"] == str(root_a.resolve())
    assert body_b["root"] == str(root_b.resolve())
    assert body_a["secret"] != body_b["secret"]

    # 3. Re-attaching a new scope to an existing ASGI app updates subsequent requests without leaving the old scope pinned.
    attach_server_runtime(app_a, scope_b)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app_a), base_url="http://a") as client_a_rebound:
        resp_rebound = await client_a_rebound.get("/whoami")
        assert resp_rebound.status_code == 200
        body_rebound = resp_rebound.json()
    assert body_rebound["root"] == str(root_b.resolve())
    assert body_rebound["secret"] == body_b["secret"]


async def test_catalog_reload_ordering_is_isolated_per_runtime_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A faster reload in runtime scope B never drops an earlier in-flight reload in runtime scope A."""
    from types import SimpleNamespace
    from typing import Any, cast

    from lib.catalog import builtin_models, user_entries
    from lib.catalog import query as catalog_query
    from server.routers.providers import provider_models
    from server.runtime_scope import ServerRuntimeScope

    scope_a = ServerRuntimeScope.create()
    scope_b = ServerRuntimeScope.create()

    first_entry = next(entry for entry in catalog_query.catalog_data().entries if entry.media_type == "text")
    edited_a = user_entries.edited_entry(first_entry, display_name="Scope A Entry")
    edited_b = user_entries.edited_entry(first_entry, display_name="Scope B Entry")
    newer_a = user_entries.edited_entry(first_entry, display_name="Scope A Newer")

    a_started = asyncio.Event()
    b_finished = asyncio.Event()

    async def _fake_load_entries(session: Any) -> user_entries.UserEntries:
        tag = cast(str, session)
        if tag == "a-slow":
            a_started.set()
            await asyncio.wait_for(b_finished.wait(), timeout=5.0)
            return user_entries.UserEntries([edited_a], frozenset())
        if tag == "b-fast":
            return user_entries.UserEntries([edited_b], frozenset())
        if tag == "a-newer":
            return user_entries.UserEntries([newer_a], frozenset())
        raise AssertionError(f"unexpected tag {tag!r}")

    monkeypatch.setattr(user_entries, "load_user_entries", _fake_load_entries)

    async def _reload_entries_in(scope: ServerRuntimeScope, tag: str) -> None:
        with scope.bind():
            await user_entries.reload_user_entries(cast(Any, tag))

    task_a = asyncio.create_task(_reload_entries_in(scope_a, "a-slow"))
    await asyncio.wait_for(a_started.wait(), timeout=5.0)
    await _reload_entries_in(scope_b, "b-fast")
    b_finished.set()
    await task_a

    with scope_a.bind():
        entry_in_a = catalog_query.get_entry(first_entry.key)
        assert entry_in_a is not None
        assert entry_in_a.display_name == "Scope A Entry"
    with scope_b.bind():
        entry_in_b = catalog_query.get_entry(first_entry.key)
        assert entry_in_b is not None
        assert entry_in_b.display_name == "Scope B Entry"

    # Within the SAME runtime scope A, a newer read finishing first still drops the stale older read.
    a_old_started = asyncio.Event()
    a_new_finished = asyncio.Event()

    async def _fake_load_same_scope(session: Any) -> user_entries.UserEntries:
        tag = cast(str, session)
        if tag == "a-old":
            a_old_started.set()
            await asyncio.wait_for(a_new_finished.wait(), timeout=5.0)
            return user_entries.UserEntries([edited_a], frozenset())
        return user_entries.UserEntries([newer_a], frozenset())

    monkeypatch.setattr(user_entries, "load_user_entries", _fake_load_same_scope)
    stale_task = asyncio.create_task(_reload_entries_in(scope_a, "a-old"))
    await asyncio.wait_for(a_old_started.wait(), timeout=5.0)
    await _reload_entries_in(scope_a, "a-newer")
    a_new_finished.set()
    await stale_task
    with scope_a.bind():
        entry_in_a = catalog_query.get_entry(first_entry.key)
        assert entry_in_a is not None
        assert entry_in_a.display_name == "Scope A Newer"

    # Same cross-scope isolation for user-added builtin models.
    ua_started = asyncio.Event()
    ub_finished = asyncio.Event()

    def _row(model_id: str) -> Any:
        return SimpleNamespace(
            provider_id="openai",
            model_id=model_id,
            media_type="text",
            multiplier=1.0,
            entry_binding=None,
            capability_overrides=None,
            endpoint=None,
        )

    async def _fake_list_user_added(session: Any) -> list[Any]:
        tag = cast(str, session)
        if tag == "ua-slow":
            ua_started.set()
            await asyncio.wait_for(ub_finished.wait(), timeout=5.0)
            return [_row("scope-a-custom-model")]
        return [_row("scope-b-custom-model")]

    monkeypatch.setattr(builtin_models, "list_user_added_rows", _fake_list_user_added)

    async def _reload_user_added_in(scope: ServerRuntimeScope, tag: str) -> None:
        with scope.bind():
            await provider_models.reload_user_added_models(cast(Any, tag))

    ua_task = asyncio.create_task(_reload_user_added_in(scope_a, "ua-slow"))
    await asyncio.wait_for(ua_started.wait(), timeout=5.0)
    await _reload_user_added_in(scope_b, "ub-fast")
    ub_finished.set()
    await ua_task

    with scope_a.bind():
        assert "scope-a-custom-model" in catalog_query.list_models("openai")
        assert "scope-b-custom-model" not in catalog_query.list_models("openai")
    with scope_b.bind():
        assert "scope-b-custom-model" in catalog_query.list_models("openai")
        assert "scope-a-custom-model" not in catalog_query.list_models("openai")

    # Mutating returned CatalogModel collection fields in one scope must never pollute another scope's pure index.
    scope_c = ServerRuntimeScope.create()
    scope_d = ServerRuntimeScope.create()
    with scope_c.bind():
        models_c = catalog_query.list_models("openai")
        sample_id = next(iter(models_c))
        original_caps = list(models_c[sample_id].capabilities)
        assert original_caps
        models_c[sample_id].capabilities.clear()
        single_c = catalog_query.get_model("openai", sample_id)
        assert single_c is not None
        assert single_c.capabilities == original_caps
        single_c.capabilities.clear()
        listed_c = catalog_query.require_listed("openai", sample_id, single_c.media_type)
        assert listed_c.capabilities == original_caps
        listed_c.capabilities.clear()
    with scope_d.bind():
        model_d = catalog_query.get_model("openai", sample_id)
        assert model_d is not None
        assert model_d.capabilities == original_caps
        assert catalog_query.list_models("openai")[sample_id].capabilities == original_caps
