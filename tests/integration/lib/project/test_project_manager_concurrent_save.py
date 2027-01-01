"""剧本并发写入竞态防护测试。

覆盖 `save_script` 在并发 PATCH 下的原子性，以及 lock 文件命名不会泄露到
`list_scripts()` 或项目导出 ZIP。
"""

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import portalocker
import pytest

from lib.agent.profile_manifest import ContentMode
from lib.artifacts.version_manager import VersionManager
from lib.project import project_manager as project_manager_module
from lib.project import project_trash
from lib.project.project_manager import ProjectManager, ScriptWriteConflict
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION


def _seed_project(pm: ProjectManager, name: str) -> None:
    """创建一个最小可用的项目 + 初始 episode_1 剧本。"""
    pm.create_project(name)
    pm.save_project(
        name,
        {
            "name": name,
            "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
            "episodes": [],
            "metadata": {"created_at": "2025-01-01", "updated_at": "2025-01-01"},
        },
    )


def _make_script(episode: int, payload_size: int) -> dict:
    """构造一个结构合法的旁白/解说剧本，segment 数量决定 JSON 体积。"""
    filler = "填充文本 " * (payload_size // 10 + 1)
    return {
        "episode": episode,
        "title": f"Episode {episode}",
        "content_mode": "narration",
        "summary": "测试摘要",
        "novel": {"title": "测试小说", "chapter": f"第{episode}章"},
        "segments": [
            {
                "segment_id": f"E{episode}S{i}",
                "duration_seconds": 4,
                "novel_text": filler,
                "characters_in_segment": ["角色A"],
                "image_prompt": filler,
                "video_prompt": "转身",
            }
            for i in range(payload_size)
        ],
    }


class TestSaveScriptConcurrency:
    def test_model_rename_protects_unreferenced_project_until_commit(self, tmp_path: Path) -> None:
        pm = ProjectManager(tmp_path)
        _seed_project(pm, "demo")
        pm.save_script("demo", _make_script(1, 1), "episode_1.json")
        root = pm.get_project_path("demo")
        # 另一写者可以拿到分集锁，但镜头与项目设置落盘共用的项目锁仍由改名事务持有。
        with (
            pm.rename_model_references("ark/old", "ark/new"),
            portalocker.Lock(root / "scripts" / ".episode_1.json.lock", timeout=0),
            pytest.raises(portalocker.AlreadyLocked),
            portalocker.Lock(root / ".project.json.lock", timeout=0),
        ):
            pytest.fail("模型提交前仍可写入旧引用")

    def test_removed_entry_media_cleanup_keeps_script_writers_locked_out(self, tmp_path: Path, monkeypatch) -> None:
        pm = ProjectManager(tmp_path)
        _seed_project(pm, "demo")
        script = _make_script(1, 1)
        pm.save_script("demo", script, "episode_1.json")
        project_path = pm.get_project_path("demo")
        current = project_path / "videos" / "scene_E1S0.mp4"
        current.parent.mkdir(parents=True, exist_ok=True)
        current.write_bytes(b"old-video")
        versions = VersionManager(project_path)
        versions.add_version("videos", "E1S0", "old", source_file=current)
        script_lock = project_path / "scripts" / ".episode_1.json.lock"
        checked: list[str] = []
        original_record = project_trash.record_deletion

        def guarded_record(project_dir: Path, obj, files, **kwargs):
            with (
                pytest.raises(portalocker.AlreadyLocked),
                portalocker.Lock(script_lock, timeout=0, flags=portalocker.LOCK_EX | portalocker.LOCK_NB),
            ):
                pass
            checked.append(obj["id"])
            return original_record(project_dir, obj, files, **kwargs)

        monkeypatch.setattr(project_trash, "record_deletion", guarded_record)
        script["segments"][0]["segment_id"] = "E1S1"
        pm.save_script("demo", script, "episode_1.json")

        assert checked == ["E1S0"]
        assert not current.exists()
        assert not versions.has_versions("videos", "E1S0")

    def test_same_name_project_creation_claims_directory_atomically(self, tmp_path: Path) -> None:
        pm = ProjectManager(tmp_path)
        project_dir = pm.projects_dir / "demo"
        barrier = threading.Barrier(2)

        def create(mode: ContentMode) -> Path:
            barrier.wait(timeout=5)
            return pm.create_project("demo", mode)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(create, mode) for mode in ("drama", "narration")]
            outcomes = []
            for future in futures:
                try:
                    outcomes.append(future.result(timeout=10))
                except FileExistsError as exc:
                    outcomes.append(exc)

        assert sum(isinstance(outcome, Path) for outcome in outcomes) == 1
        assert sum(isinstance(outcome, FileExistsError) for outcome in outcomes) == 1
        assert (project_dir / "project.json").exists()

    async def test_async_file_lock_wait_keeps_event_loop_responsive(self, tmp_path: Path, monkeypatch) -> None:
        pm = ProjectManager(tmp_path)
        path = tmp_path / "draft.json"
        held = threading.Event()
        release = threading.Event()

        def hold_lock() -> None:
            with pm.file_lock(path):
                held.set()
                release.wait()

        holder = threading.Thread(target=hold_lock)
        holder.start()
        task: asyncio.Task[None] | None = None
        try:
            assert await asyncio.to_thread(held.wait, 1)

            attempted = asyncio.Event()
            entered = asyncio.Event()
            original_lock = project_manager_module.portalocker.lock

            def tracked_lock(*args, **kwargs) -> None:
                attempted.set()
                original_lock(*args, **kwargs)

            monkeypatch.setattr(project_manager_module.portalocker, "lock", tracked_lock)

            async def contend() -> None:
                async with pm.async_file_lock(path):
                    entered.set()

            task = asyncio.create_task(contend())
            await asyncio.wait_for(attempted.wait(), timeout=1)
            assert not entered.is_set()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            release.set()
            holder.join(timeout=1)

        async with pm.async_file_lock(path):
            pass

    async def test_async_file_lock_closes_handle_when_cancelled_while_opening(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        pm = ProjectManager(tmp_path)
        path = tmp_path / "draft.json"
        opened: list[Any] = []
        handle_ready = threading.Event()
        release = threading.Event()
        original_open = Path.open

        def gated_open(self: Path, *args, **kwargs):
            handle = original_open(self, *args, **kwargs)
            if self.name == ".draft.json.lock":
                opened.append(handle)
                handle_ready.set()
                release.wait(5)
            return handle

        monkeypatch.setattr(Path, "open", gated_open)

        async def enter() -> None:
            async with pm.async_file_lock(path):
                pass

        task = asyncio.create_task(enter())
        try:
            assert await asyncio.to_thread(handle_ready.wait, 5)
            task.cancel()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert len(opened) == 1
        assert opened[0].closed

    async def test_async_file_lock_propagates_non_contention_errors(self, tmp_path: Path, monkeypatch) -> None:
        pm = ProjectManager(tmp_path)

        def fail_lock(*_args, **_kwargs) -> None:
            raise project_manager_module.portalocker.LockException("lock backend failed")

        monkeypatch.setattr(project_manager_module.portalocker, "lock", fail_lock)

        with pytest.raises(project_manager_module.portalocker.LockException, match="lock backend failed"):
            async with pm.async_file_lock(tmp_path / "draft.json"):
                pass

    def test_save_script_rejects_stale_expected_revision(self, tmp_path: Path) -> None:
        pm = ProjectManager(tmp_path)
        name = "proj-occ"
        _seed_project(pm, name)
        path = pm.save_script(name, _make_script(1, payload_size=4), "episode_1.json")
        baseline = json.loads(path.read_text(encoding="utf-8"))["metadata"]["revision"]

        newer = _make_script(1, payload_size=5)
        pm.save_script(name, newer, "episode_1.json")

        with pytest.raises(ScriptWriteConflict) as caught:
            pm.save_script(
                name,
                _make_script(1, payload_size=6),
                "episode_1.json",
                expected_revision=baseline,
            )

        assert caught.value.expected == baseline
        assert caught.value.actual == pm.load_script(name, "episode_1.json")["metadata"]["revision"]
        assert len(pm.load_script(name, "episode_1.json")["segments"]) == 5

    def test_save_script_atomicity_during_read(self, tmp_path: Path) -> None:
        """写入流程中并发 load_script 不应看到半写入/损坏状态。"""
        pm = ProjectManager(tmp_path)
        name = "proj-rw"
        _seed_project(pm, name)

        def snapshot(size: int) -> dict:
            return _make_script(1, payload_size=size) | {"title": f"snapshot-{size}"}

        expected = {f"snapshot-{size}": snapshot(size)["segments"] for size in range(40, 70)}
        pm.save_script(name, snapshot(60), "episode_1.json")

        stop = threading.Event()
        errors: list[Exception] = []
        writes = 0
        reads = [0, 0]

        def _writer() -> None:
            nonlocal writes
            try:
                while writes < 30 and not stop.is_set():
                    pm.save_script(name, snapshot(40 + writes), "episode_1.json")
                    writes += 1
            except Exception as e:
                errors.append(e)
            finally:
                stop.set()

        def _reader(index: int) -> None:
            try:
                while not stop.is_set():
                    script = pm.load_script(name, "episode_1.json")
                    assert script["episode"] == 1
                    assert script["segments"] == expected[script["title"]]
                    reads[index] += 1
            except Exception as e:
                errors.append(e)
                stop.set()

        readers = [threading.Thread(target=_reader, args=(i,)) for i in range(2)]
        writer = threading.Thread(target=_writer)
        for thread in [*readers, writer]:
            thread.start()
        writer.join(timeout=10)
        stop.set()
        for thread in readers:
            thread.join(timeout=5)

        assert not any(thread.is_alive() for thread in [*readers, writer])
        assert errors == [], f"并发读写中出现异常：{errors[:3]}"
        assert writes == 30
        assert all(reads), reads


class TestLockPathAliasing:
    def test_aliased_filenames_share_single_lock(self, tmp_path: Path) -> None:
        """`./episode_1.json`、`episode_1.json`、`scripts/episode_1.json` 必须解析到同一把锁文件。"""
        pm = ProjectManager(tmp_path)
        name = "proj-alias"
        _seed_project(pm, name)
        pm.save_script(name, _make_script(1, payload_size=10), "episode_1.json")

        scripts_dir = pm.get_project_path(name) / "scripts"

        lock_paths = set()
        for alias in ["episode_1.json", "./episode_1.json", "scripts/episode_1.json"]:
            with pm.locked_script(name, alias):
                hidden = [p for p in scripts_dir.iterdir() if p.name.startswith(".") and p.name.endswith(".lock")]
                assert len(hidden) == 1, f"期望唯一锁文件，实际 {[p.name for p in hidden]}"
                lock_paths.add(hidden[0].resolve())
                with (
                    pytest.raises(portalocker.AlreadyLocked),
                    portalocker.Lock(
                        scripts_dir / ".episode_1.json.lock", timeout=0, flags=portalocker.LOCK_EX | portalocker.LOCK_NB
                    ),
                ):
                    pytest.fail(f"{alias} 未持有规范路径的剧本锁")

        assert len(lock_paths) == 1, f"别名应共享同一锁文件，实际产生 {lock_paths}"
        project_dir = pm.get_project_path(name)
        strays = [
            p.name for p in project_dir.iterdir() if p.is_file() and p.name.endswith(".lock") and "episode" in p.name
        ]
        assert strays == [], f"项目根目录不应出现 script 锁文件残留，实际 {strays}"


class TestConcurrentReadModifyWrite:
    """并发 read-modify-write 不应丢更新。"""

    def test_concurrent_update_scene_asset_preserves_all(self, tmp_path: Path) -> None:
        """并发对不同 segment 调用 update_scene_asset，所有写入都必须持久化。

        整段 read-modify-write 必须收进 locked_script 的单锁内：读在锁外时多个线程会拿到
        同一份快照并互相覆盖，只有最后一个写者的更新存活。
        """
        pm = ProjectManager(tmp_path)
        name = "proj-rmw"
        _seed_project(pm, name)

        n = 24
        pm.save_script(name, _make_script(1, payload_size=n), "episode_1.json")

        barrier = threading.Barrier(n)

        def _writer(i: int) -> None:
            barrier.wait()
            pm.update_scene_asset(
                project_name=name,
                script_filename="episode_1.json",
                scene_id=f"E1S{i}",
                asset_type="video_clip",
                asset_path=f"videos/scene_{i}.mp4",
            )

        with ThreadPoolExecutor(max_workers=n) as pool:
            futures = [pool.submit(_writer, i) for i in range(n)]
            for fut in as_completed(futures):
                fut.result()

        loaded = pm.load_script(name, "episode_1.json")
        by_id = {s["segment_id"]: s for s in loaded["segments"]}
        for i in range(n):
            ga = by_id[f"E1S{i}"].get("generated_assets") or {}
            assert ga.get("video_clip") == f"videos/scene_{i}.mp4", f"E1S{i} 的更新丢失：{ga}"
