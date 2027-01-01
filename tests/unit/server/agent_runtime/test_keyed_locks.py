"""KeyedLocks — 按键弱引用锁注册表。"""

import asyncio
import gc

from server.agent_runtime.keyed_locks import KeyedLocks


class TestKeyedLocks:
    async def test_different_keys_get_independent_locks(self):
        locks = KeyedLocks()
        assert locks.lock_for("k1") is not locks.lock_for("k2")

    async def test_lock_serializes_concurrent_holders(self):
        locks = KeyedLocks()
        order: list[str] = []

        async def _critical(tag: str) -> None:
            async with locks.lock_for("k"):
                order.append(f"{tag}-in")
                await asyncio.sleep(0)
                order.append(f"{tag}-out")

        await asyncio.gather(_critical("a"), _critical("b"))
        assert order in (["a-in", "a-out", "b-in", "b-out"], ["b-in", "b-out", "a-in", "a-out"])

    async def test_unreferenced_lock_is_collected(self):
        """无协程持有/等待时锁对象自动回收，不为每个键永久驻留内存。"""
        locks = KeyedLocks()
        locks.lock_for("k1")
        gc.collect()
        assert len(locks) == 0
        assert "k1" not in locks
