"""N+1 SQL query count regression tests for background ingest/relay/lease sweeps."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lib.asset_library.ingest import INGEST_HOLDER_PREFIX, ingest_holder, release_ingest_holds
from lib.db.models.asset_library import ProviderAssetLink
from lib.db.models.external_image_lease import ExternalImageLease
from lib.db.models.object_storage import FormalObject, FormalObjectRef, RelayObject
from lib.material.external_image_supply import _due_lease_ids, _sweep_orphan_s3_relay_leases
from lib.material.formal_objects import REF_ACTIVE
from lib.object_storage.relay import _due_relay_ids

pytestmark = pytest.mark.uses_db


@contextmanager
def _count_sql(session_factory: async_sessionmaker[AsyncSession]):
    engine = session_factory.kw["bind"]
    sync_engine = engine.sync_engine
    statements: list[str] = []

    def _on_execute(conn, cursor, statement, parameters, context, executemany):
        del conn, cursor, parameters, context, executemany
        statements.append(statement)

    event.listen(sync_engine, "before_cursor_execute", _on_execute)
    try:
        yield statements
    finally:
        event.remove(sync_engine, "before_cursor_execute", _on_execute)


def _make_link(idx: int, *, state: str, settled_at: datetime | None = None) -> ProviderAssetLink:
    return ProviderAssetLink(
        project_name="demo",
        content_version_id=f"cv-{idx}",
        content_digest=f"{idx:064x}",
        resource_type="characters",
        resource_id=f"Hero_{idx}",
        version=1,
        locator_path=f"versions/characters/Hero_{idx}_v1.png",
        origin="uploaded",
        account_id=1,
        account_identity="volc:ak",
        site="volcengine",
        region="cn-beijing",
        provider_project_name="film",
        state=state,
        submit_name=f"hero-{idx}",
        settled_at=settled_at,
    )


async def test_release_ingest_holds_batches_link_lookups(session_factory: async_sessionmaker[AsyncSession]) -> None:
    """release_ingest_holds uses GROUP BY + chunked IN (2 SQL) instead of 1+N session.get calls."""
    now = datetime(2027, 1, 2, 12, 0, 0, tzinfo=UTC)
    recent = now - timedelta(minutes=20)
    old_settled = now - timedelta(hours=3)

    async with session_factory() as session:
        obj = FormalObject(
            connection_id=1,
            endpoint="https://s3.example",
            bucket="b",
            object_key="arcreel-materials/k1",
            content_digest="a" * 64,
            size=10,
            state="stored",
        )
        session.add(obj)
        await session.flush()

        # 25 active ingest holders still within retention window (plus duplicate ref rows per holder)
        for idx in range(25):
            link = _make_link(idx, state="processing")
            session.add(link)
            await session.flush()
            holder = ingest_holder(link.id)
            session.add(
                FormalObjectRef(
                    object_id=obj.id,
                    holder_kind="task",
                    holder_id=holder,
                    content_version_id=f"cv-{idx}-a",
                    state=REF_ACTIVE,
                    created_at=recent - timedelta(minutes=5),
                    updated_at=recent - timedelta(minutes=5),
                )
            )
            session.add(
                FormalObjectRef(
                    object_id=obj.id,
                    holder_kind="task",
                    holder_id=holder,
                    content_version_id=f"cv-{idx}-b",
                    state=REF_ACTIVE,
                    created_at=recent,
                    updated_at=recent,
                )
            )
        # Non-numeric holder suffix still within 25h window must not crash
        session.add(
            FormalObjectRef(
                object_id=obj.id,
                holder_kind="task",
                holder_id=f"{INGEST_HOLDER_PREFIX}not-a-number",
                content_version_id="cv-non-num",
                state=REF_ACTIVE,
                created_at=recent,
                updated_at=recent,
            )
        )
        await session.commit()

    with _count_sql(session_factory) as statements:
        deleted = await release_ingest_holds(session_factory, now=now)

    assert deleted == 0
    assert len(statements) == 2, f"Expected 2 batched queries, got {len(statements)}: {statements}"

    # Now add 1 expired settled link + 1 missing-link expired hold and confirm only those expire.
    async with session_factory() as session:
        settled_link = _make_link(99, state="active", settled_at=old_settled)
        session.add(settled_link)
        await session.flush()
        obj_id = (await session.execute(select(FormalObject.id))).scalar_one()
        session.add(
            FormalObjectRef(
                object_id=obj_id,
                holder_kind="task",
                holder_id=ingest_holder(settled_link.id),
                content_version_id="cv-settled",
                state=REF_ACTIVE,
                created_at=old_settled,
                updated_at=old_settled,
            )
        )
        session.add(
            FormalObjectRef(
                object_id=obj_id,
                holder_kind="task",
                holder_id=f"{INGEST_HOLDER_PREFIX}999999",
                content_version_id="cv-missing",
                state=REF_ACTIVE,
                created_at=now - timedelta(hours=30),
                updated_at=now - timedelta(hours=30),
            )
        )
        await session.commit()

    await release_ingest_holds(session_factory, now=now)
    async with session_factory() as session:
        remaining_holders = set(
            (
                await session.execute(
                    select(FormalObjectRef.holder_id).where(
                        FormalObjectRef.holder_kind == "task",
                        FormalObjectRef.state == REF_ACTIVE,
                    )
                )
            ).scalars()
        )
    assert ingest_holder(settled_link.id) not in remaining_holders
    assert f"{INGEST_HOLDER_PREFIX}999999" not in remaining_holders
    assert len(remaining_holders) == 26


async def test_due_relay_ids_batches_links_and_leases(session_factory: async_sessionmaker[AsyncSession]) -> None:
    """_due_relay_ids uses 1 outerjoin + 1 chunked lease SELECT instead of 1+2N queries."""
    now = datetime(2027, 1, 2, 12, 0, 0, tzinfo=UTC)
    due_relay_ids_expected: list[int] = []

    async with session_factory() as session:
        for idx in range(25):
            is_due = idx % 5 == 0
            link = _make_link(
                idx,
                state="active" if is_due else "processing",
                settled_at=now - timedelta(hours=2) if is_due else None,
            )
            session.add(link)
            await session.flush()

            created = now - timedelta(hours=2) if is_due else now - timedelta(minutes=15)
            relay = RelayObject(
                connection_id=1,
                endpoint="https://s3.example",
                bucket="b",
                object_key=f"arcreel-relay/20270102/r{idx}.png",
                link_id=link.id,
                state="retained",
                url_expires_at=created + timedelta(hours=24),
                next_attempt_at=(now + timedelta(minutes=10)) if idx == 0 else None,
                created_at=created,
                updated_at=created,
            )
            session.add(relay)
            await session.flush()

            # Older expired lease + newer active lease on same relay: latest lease ID must win.
            session.add(
                ExternalImageLease(
                    lease_id=f"lease-old-{idx}",
                    holder_kind="ingest",
                    holder_id=str(link.id),
                    holder_key=f"ingest:{link.id}",
                    purpose="asset_ingest",
                    mode="s3_relay",
                    content_digest=f"{idx:064x}",
                    file_ext=".png",
                    content_type="image/png",
                    size_bytes=10,
                    connection_id=1,
                    bucket="b",
                    object_key=relay.object_key,
                    relay_object_id=relay.id,
                    state="active",
                    signed_at=now - timedelta(hours=30),
                    expires_at=now - timedelta(hours=6),
                    created_at=now - timedelta(hours=30),
                    updated_at=now - timedelta(hours=30),
                )
            )
            await session.flush()
            session.add(
                ExternalImageLease(
                    lease_id=f"lease-new-{idx}",
                    holder_kind="ingest",
                    holder_id=str(link.id),
                    holder_key=f"ingest:{link.id}",
                    purpose="asset_ingest",
                    mode="s3_relay",
                    content_digest=f"{idx:064x}",
                    file_ext=".png",
                    content_type="image/png",
                    size_bytes=10,
                    connection_id=1,
                    bucket="b",
                    object_key=relay.object_key,
                    relay_object_id=relay.id,
                    state="active",
                    signed_at=created,
                    expires_at=created + timedelta(hours=24),
                    created_at=created,
                    updated_at=created,
                )
            )
            # idx == 0 is backed off by next_attempt_at > now
            if is_due and idx != 0:
                due_relay_ids_expected.append(relay.id)
        await session.commit()

    with _count_sql(session_factory) as statements:
        actual_due = await _due_relay_ids(session_factory, now)

    assert actual_due == due_relay_ids_expected
    assert len(statements) == 2, f"Expected 2 batched queries, got {len(statements)}: {statements}"


async def test_sweep_orphan_s3_relay_leases_and_due_lease_ids_avoid_n_plus_one(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """_sweep_orphan_s3_relay_leases and _due_lease_ids use O(1) SQL queries regardless of lease count."""
    now = datetime(2027, 1, 2, 12, 0, 0, tzinfo=UTC)
    recent = now - timedelta(minutes=10)
    old = now - timedelta(hours=3)

    async with session_factory() as session:
        # 1) 20 live s3_relay leases pointing to retained relays -> 0 orphans (must be 1 read query, 0 writes)
        live_relays: list[RelayObject] = []
        for idx in range(20):
            relay = RelayObject(
                connection_id=1,
                endpoint="https://s3.example",
                bucket="b",
                object_key=f"arcreel-relay/live/{idx}.png",
                state="retained",
                url_expires_at=now + timedelta(hours=20),
                created_at=recent,
                updated_at=recent,
            )
            session.add(relay)
            live_relays.append(relay)
        await session.flush()

        for idx, relay in enumerate(live_relays):
            session.add(
                ExternalImageLease(
                    lease_id=f"s3-live-{idx}",
                    holder_kind="task",
                    holder_id=f"t-{idx}",
                    holder_key=f"task:t-{idx}",
                    purpose="video_ref",
                    mode="s3_relay",
                    content_digest=f"{idx:064x}",
                    file_ext=".png",
                    content_type="image/png",
                    size_bytes=10,
                    connection_id=1,
                    bucket="b",
                    object_key=relay.object_key,
                    relay_object_id=relay.id,
                    state="active",
                    signed_at=recent,
                    expires_at=now + timedelta(hours=20),
                )
            )

        # 2) 20 formal_object ingest leases for _due_lease_ids batching check
        expected_due_formal: list[int] = []
        for idx in range(20):
            is_due = idx < 3
            link = _make_link(
                100 + idx,
                state="active" if is_due else "processing",
                settled_at=old if is_due else None,
            )
            session.add(link)
            await session.flush()
            lease = ExternalImageLease(
                lease_id=f"formal-{idx}",
                holder_kind="ingest",
                holder_id=str(link.id),
                holder_key=f"ingest:{link.id}",
                purpose="asset_ingest",
                mode="formal_object",
                content_digest=f"{(100 + idx):064x}",
                file_ext=".png",
                content_type="image/png",
                size_bytes=10,
                connection_id=1,
                bucket="b",
                object_key=f"arcreel-materials/f{idx}",
                state="active",
                signed_at=old if is_due else recent,
                expires_at=(old if is_due else recent) + timedelta(hours=24),
            )
            session.add(lease)
            await session.flush()
            if is_due:
                expected_due_formal.append(lease.id)
        await session.commit()

    with _count_sql(session_factory) as idle_orphan_stmts:
        await _sweep_orphan_s3_relay_leases(session_factory, now=now)
    assert len(idle_orphan_stmts) == 1, f"Expected 1 read query when 0 orphans, got {len(idle_orphan_stmts)}"

    with _count_sql(session_factory) as formal_due_stmts:
        actual_due_formal = await _due_lease_ids(session_factory, "formal_object", now)
    assert actual_due_formal == expected_due_formal
    assert len(formal_due_stmts) == 2, f"Expected 2 batched queries in _due_lease_ids, got {len(formal_due_stmts)}"

    # 3) Add 10 deleted-relay orphans + 10 NULL/missing-relay orphans -> 2 SQL (1 SELECT + 1 bulk UPDATE)
    async with session_factory() as session:
        deleted_relay = RelayObject(
            connection_id=1,
            endpoint="https://s3.example",
            bucket="b",
            object_key="arcreel-relay/deleted.png",
            state="deleted",
            deleted_at=old,
        )
        session.add(deleted_relay)
        await session.flush()
        for idx in range(10):
            session.add(
                ExternalImageLease(
                    lease_id=f"s3-del-orphan-{idx}",
                    holder_kind="task",
                    holder_id=f"td-{idx}",
                    holder_key=f"task:td-{idx}",
                    purpose="video_ref",
                    mode="s3_relay",
                    content_digest=f"{(200 + idx):064x}",
                    file_ext=".png",
                    content_type="image/png",
                    size_bytes=10,
                    relay_object_id=deleted_relay.id,
                    state="active",
                )
            )
            session.add(
                ExternalImageLease(
                    lease_id=f"s3-null-orphan-{idx}",
                    holder_kind="task",
                    holder_id=f"tn-{idx}",
                    holder_key=f"task:tn-{idx}",
                    purpose="video_ref",
                    mode="s3_relay",
                    content_digest=f"{(300 + idx):064x}",
                    file_ext=".png",
                    content_type="image/png",
                    size_bytes=10,
                    relay_object_id=None if idx % 2 == 0 else 999999,
                    state="preparing",
                )
            )
        await session.commit()

    with _count_sql(session_factory) as orphan_sweep_stmts:
        await _sweep_orphan_s3_relay_leases(session_factory, now=now)
    assert len(orphan_sweep_stmts) == 2, f"Expected 2 batched queries (SELECT + UPDATE), got {len(orphan_sweep_stmts)}"

    async with session_factory() as session:
        states = dict(
            (
                await session.execute(
                    select(ExternalImageLease.lease_id, ExternalImageLease.state).where(
                        ExternalImageLease.mode == "s3_relay"
                    )
                )
            ).all()
        )
    assert all(states[f"s3-live-{i}"] == "active" for i in range(20))
    assert all(states[f"s3-del-orphan-{i}"] == "cleaned" for i in range(10))
    assert all(states[f"s3-null-orphan-{i}"] == "cleaned" for i in range(10))
