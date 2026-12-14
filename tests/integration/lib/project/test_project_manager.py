import asyncio
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactManifestEntry, ProjectArtifactManifestAdapter
from lib.backends.providers import CallPurpose
from lib.project.project_manager import ProjectManager
from lib.project.project_store import OverviewInputsChangedError
from lib.script.script_structure_validator import ScriptStructureValidationError
from tests.fakes import FakeTextGenerator, use_text_generator

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _narration_script(resource_id: str) -> dict:
    return {
        "episode": 1,
        "title": "Episode 1",
        "content_mode": "narration",
        "duration_seconds": 4,
        "summary": "",
        "novel": {"title": "Demo", "chapter": "Chapter 1"},
        "segments": [
            {
                "segment_id": resource_id,
                "duration_seconds": 4,
                "segment_break": False,
                "novel_text": "text",
                "characters_in_segment": [],
                "scenes": [],
                "props": [],
                "image_prompt": "image",
                "video_prompt": "video",
                "generated_assets": {},
            }
        ],
    }


def _seed_episode_resource_claims(project_dir: Path, resource_id: str):
    adapter = ProjectArtifactManifestAdapter(project_dir)
    keys = ArtifactKey.episode_resource_artifacts(1, resource_id)
    for index, key in enumerate(keys):
        adapter.put_entry(
            key,
            ArtifactManifestEntry(
                artifact_path=f"formal/{resource_id}-{index}.bin",
                basis_digest=f"sha256-v1:{index:064x}",
            ),
        )
    return adapter, keys


class _FakeTextBackend:
    def __init__(self, language: str = "zh"):
        self._language = language
        self.last_request = None

    @property
    def name(self):
        return "fake"

    @property
    def model(self):
        return "fake-model"

    @property
    def capabilities(self):
        return set()

    async def generate(self, request):
        from lib.backends.text_backends.base import TextGenerationResult

        self.last_request = request
        return TextGenerationResult(
            text=json.dumps(
                {
                    "synopsis": "故事梗概",
                    "genre": "悬疑",
                    "theme": "真相",
                    "world_setting": "古代",
                    "language": self._language,
                },
                ensure_ascii=False,
            ),
            provider="fake",
            model="fake-model",
        )


class TestProjectManager:
    @pytest.mark.parametrize("write_mode", ["fresh", "save", "locked"])
    def test_script_structure_guard_rejects_invalid_writes_unless_validation_is_disabled(self, tmp_path, write_mode):
        pm = ProjectManager(tmp_path)
        project_dir = pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        if write_mode != "fresh":
            pm.save_script("demo", _narration_script("E1S01"), "episode_1.json")
        script_path = project_dir / "scripts" / "episode_1.json"
        before_script = script_path.read_bytes() if script_path.exists() else None
        before_project = (project_dir / "project.json").read_bytes()
        invalid = _narration_script("E1S01")
        invalid["segments"][0]["duration_seconds"] = -1

        if write_mode == "locked":
            with pytest.raises(ScriptStructureValidationError), pm.locked_script("demo", "episode_1.json") as script:
                script["segments"][0]["duration_seconds"] = -1
        else:
            with pytest.raises(ScriptStructureValidationError):
                pm.save_script("demo", invalid, "episode_1.json")

        assert (script_path.read_bytes() if script_path.exists() else None) == before_script
        assert (project_dir / "project.json").read_bytes() == before_project

        if write_mode == "locked":
            with pm.locked_script("demo", "episode_1.json", validate=False) as script:
                script["segments"][0]["duration_seconds"] = -1
        else:
            pm.save_script("demo", invalid, "episode_1.json", validate=False)

        assert pm.load_script("demo", "episode_1.json")["segments"][0]["duration_seconds"] == -1

    @pytest.mark.asyncio
    async def test_generate_overview_declares_project_overview_purpose(self, tmp_path, monkeypatch):
        from lib.backends.text_generator import TextGenerator

        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo")
        pm.update_project("demo", lambda p: p.update(whole_source_files=[{"source_file": "source/1.txt"}]))
        _write(pm.get_project_path("demo") / "source" / "1.txt", "source body")
        captured: dict[str, object] = {}
        original_create = TextGenerator.create

        async def capture_create(task_type, project_name=None, *, purpose):
            captured["purpose"] = purpose
            return await original_create(task_type, project_name, purpose=purpose)

        async def fake_backend(*args, **kwargs):
            return _FakeTextBackend(), SimpleNamespace(
                provider_id="gemini-aistudio", max_output_tokens=None, is_custom=False, reasoning_effort=None
            )

        use_text_generator(monkeypatch, capture_create)
        monkeypatch.setattr("lib.backends.text_generator.resolve_and_assemble_text", fake_backend)

        overview = await pm.generate_overview("demo")

        assert overview["genre"] == "悬疑"
        assert captured["purpose"] is CallPurpose.PROJECT_OVERVIEW

    def test_delete_continues_after_a_concurrent_cleanup_removed_an_empty_subdirectory(self, tmp_path, monkeypatch):
        """删除中途并发的残余目录清理先删掉了一个空目录：rmtree 报目录不存在，但项目目录还在，要接着删净。"""
        pm = ProjectManager(tmp_path / "projects")
        project_dir = pm.create_project("demo")
        real_rmtree = shutil.rmtree
        raced: list[Path] = []

        def _rmtree_raced_by_cleanup(path):
            if not raced:
                raced.append(path)
                raise FileNotFoundError(path / "videos")
            real_rmtree(path)

        monkeypatch.setattr(shutil, "rmtree", _rmtree_raced_by_cleanup)
        pm.delete_project_directory("demo")
        assert raced == [project_dir]
        assert not project_dir.exists()

    def test_filesystem_script_binding_forgets_unbound_resource_claims(self, tmp_path):
        pm = ProjectManager(tmp_path / "projects")
        project_dir = pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        (project_dir / "scripts" / "episode_1.json").write_text(
            json.dumps(_narration_script("E1S02")),
            encoding="utf-8",
        )
        adapter, old_keys = _seed_episode_resource_claims(project_dir, "E1S01")

        pm.sync_episode_from_script("demo", "episode_1.json")

        assert pm.load_project("demo")["episodes"][0]["script_file"] == "scripts/episode_1.json"
        assert all(adapter.get_entry(key) is None for key in old_keys)

    def test_save_script_binding_forgets_unbound_resource_claims(self, tmp_path):
        pm = ProjectManager(tmp_path / "projects")
        project_dir = pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        adapter, old_keys = _seed_episode_resource_claims(project_dir, "E1S01")

        pm.save_script("demo", _narration_script("E1S02"), "episode_1.json", validate=False)

        assert pm.load_project("demo")["episodes"][0]["script_file"] == "scripts/episode_1.json"
        assert all(adapter.get_entry(key) is None for key in old_keys)

    def test_save_script_rejects_mismatch_before_write(self, tmp_path):
        """save_script 在 filename/内部 episode 不一致时必须写盘前 fail-fast。

        回归（codex 评审）：旧版把校验放在 sync_episode_from_script，会造成
        脚本文件已原子写、project.json 未同步的部分提交状态。
        """
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")

        bad = {
            "episode": 1,
            "title": "第十集错误标题",
            "content_mode": "narration",
            "summary": "摘要",
            "novel": {"title": "小说", "chapter": "第一章"},
            "segments": [],
        }
        with pytest.raises(ValueError, match="不一致"):
            pm.save_script("demo", bad, "episode_10.json")

        scripts_dir = pm.get_project_path("demo") / "scripts"
        assert not (scripts_dir / "episode_10.json").exists()

    @pytest.mark.parametrize("bogus_episode", [True, 0, -1])
    def test_malformed_script_episode_does_not_reach_the_ledger(self, tmp_path, bogus_episode):
        """剧本 JSON 也是裸读进来的：内部 episode 不是正整数时按「没记集号」处理，归属仍看文件名。

        认它作集号会让集元数据同步往账本里写一条 `episode: True` / `0`，而账本的集号判据只认
        正整数，那条条目此后既不被任何一集认领，又让目标态规划整体拒绝这个项目。
        """
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        script = {**_narration_script("E1S01"), "episode": bogus_episode}

        pm.save_script("demo", script, "episode_1.json", validate=False)

        [entry] = pm.load_project("demo")["episodes"]
        assert (type(entry["episode"]), entry["episode"], entry["script_file"]) == (int, 1, "scripts/episode_1.json")

    @pytest.mark.parametrize(
        "filename", ["custom.json", "scripts/ep1.json", "episode_1_old.json", "scripts/drafts/episode_1.json"]
    )
    def test_filename_that_is_not_the_canonical_name_is_rejected(self, tmp_path, filename):
        """文件名不是规范名时拒绝：写盘前不落盘，外部落盘的文件也不登记为集绑定。"""
        pm = ProjectManager(tmp_path / "projects")
        project_dir = pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        script = _narration_script("E1S01")
        stored = project_dir / "scripts" / ProjectManager.normalize_script_filename(filename)

        with pytest.raises(ValueError, match="不是规范名"):
            ProjectManager.require_filename_episode_consistency({}, filename)
        with pytest.raises(ValueError, match="不是规范名"):
            pm.save_script("demo", script, filename, validate=False)
        assert not stored.exists()

        stored.parent.mkdir(parents=True, exist_ok=True)
        stored.write_text(json.dumps(script), encoding="utf-8")
        with pytest.raises(ValueError, match="不是规范名"):
            pm.sync_episode_from_script("demo", filename)
        assert pm.load_project("demo").get("episodes", []) == []

    def test_sync_episode_rejects_filename_episode_mismatch(self, tmp_path):
        """文件名隐含集号与脚本内 episode 字段不一致时必须拒绝同步。

        回归：AI 生成 episode_10.json 但内部 episode=1 曾导致第 1 集条目被覆盖、
        第 10 集丢失，并触发 SSE 循环不停 touch metadata.updated_at。
        """
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")

        ep1 = {
            "episode": 1,
            "title": "第一集原标题",
            "content_mode": "narration",
            "segments": [{"segment_id": "E1S01", "duration_seconds": 4}],
        }
        pm.save_script("demo", ep1, "episode_1.json", validate=False)

        corrupted = {
            "episode": 1,
            "title": "第十集错误标题",
            "content_mode": "narration",
            "segments": [{"segment_id": "E10S01", "duration_seconds": 4}],
        }
        scripts_dir = pm.get_project_path("demo") / "scripts"
        (scripts_dir / "episode_10.json").write_text(json.dumps(corrupted, ensure_ascii=False), encoding="utf-8")

        with pytest.raises(ValueError, match="不一致"):
            pm.sync_episode_from_script("demo", "episode_10.json")

        proj = pm.load_project("demo")
        ep1_entry = next(ep for ep in proj["episodes"] if ep["episode"] == 1)
        assert ep1_entry["title"] == "第一集原标题"
        assert ep1_entry["script_file"] == "scripts/episode_1.json"

    @pytest.mark.parametrize(
        ("lang", "source"),
        [
            ("en", "The last train leaves at dawn."),
            ("zh", "末班列车在黎明出发。"),
            ("vi", "Chuyến tàu cuối cùng rời ga lúc bình minh."),
            ("ru", "Последний поезд уходит на рассвете."),
        ],
    )
    @pytest.mark.asyncio
    async def test_first_overview_uses_and_records_source_language(self, tmp_path, monkeypatch, lang, source):
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo")
        pm.update_project("demo", lambda p: p.update(whole_source_files=[{"source_file": "source/1.txt"}]))
        _write(pm.get_project_path("demo") / "source" / "1.txt", source)
        response = {"synopsis": source, "genre": "", "theme": "", "world_setting": "", "language": lang}
        generator = FakeTextGenerator(json.dumps(response))
        use_text_generator(monkeypatch, generator.create)

        overview = await pm.generate_overview("demo")

        (request,) = generator.requests
        assert source in request.prompt
        assert "概述使用的语言：源文语言" in request.prompt
        assert "language 填写源文的语言代码" in request.prompt
        assert overview["language"] == lang
        assert pm.load_project("demo")["source_language"] == lang

    @pytest.mark.parametrize("when", ["before", "during"])
    @pytest.mark.asyncio
    async def test_overview_preserves_explicit_project_language(self, tmp_path, monkeypatch, when):
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo")
        pm.update_project("demo", lambda p: p.update(whole_source_files=[{"source_file": "source/1.txt"}]))
        _write(pm.get_project_path("demo") / "source" / "1.txt", "The last train leaves at dawn.")

        def choose_vietnamese():
            pm.update_project("demo", lambda project: project.update(source_language="vi"))

        if when == "before":
            choose_vietnamese()

        class OverviewBackend(_FakeTextBackend):
            async def generate(self, request):
                if when == "during":
                    await asyncio.to_thread(choose_vietnamese)
                return await super().generate(request)

        backend = OverviewBackend(language="en")

        async def create_backend(*args, **kwargs):
            return backend, SimpleNamespace(
                provider_id="gemini-aistudio", max_output_tokens=None, is_custom=False, reasoning_effort=None
            )

        monkeypatch.setattr("lib.backends.text_generator.resolve_and_assemble_text", create_backend)

        if when == "during":
            with pytest.raises(OverviewInputsChangedError):
                await pm.generate_overview("demo")
            assert not pm.load_project("demo").get("overview")
        else:
            overview = await pm.generate_overview("demo")
            assert overview["language"] == "en"
        assert pm.load_project("demo")["source_language"] == "vi"
        assert backend.last_request is not None
        assert ("概述使用的语言：vi" if when == "before" else "概述使用的语言：源文语言") in backend.last_request.prompt

    @pytest.mark.asyncio
    async def test_generate_overview_invalid_language_raises(self, tmp_path, monkeypatch):
        """schema 违反 → ValidationError 干净抛出,source_language 不被写入."""
        from pydantic import ValidationError

        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo")
        pm.update_project("demo", lambda p: p.update(whole_source_files=[{"source_file": "source/1.txt"}]))
        _write(pm.get_project_path("demo") / "source" / "1.txt", "source body")

        async def _fake_create_backend(*args, **kwargs):
            return _FakeTextBackend(language="chinese"), SimpleNamespace(
                provider_id="gemini-aistudio", max_output_tokens=None, is_custom=False, reasoning_effort=None
            )

        monkeypatch.setattr("lib.backends.text_generator.resolve_and_assemble_text", _fake_create_backend)
        with pytest.raises(ValidationError):
            await pm.generate_overview("demo")
        assert "source_language" not in pm.load_project("demo")

    @pytest.mark.parametrize(
        ("content_mode", "kinds", "expected"),
        [
            ("drama", ("screenplay", "screenplay"), "screenplay"),
            ("drama", ("novel", "screenplay"), "novel"),
            ("drama", (None, None), "novel"),
            ("narration", ("screenplay", "screenplay"), "screenplay"),
        ],
    )
    @pytest.mark.asyncio
    async def test_generate_overview_routes_prompt_by_source_kinds(
        self, tmp_path, monkeypatch, content_mode, kinds, expected
    ):
        """所有创作类型按原文类型生成设定。混合、缺省时按小说处理。"""
        from lib.prompts.prompt_builders_script import build_overview_prompt

        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", content_mode=content_mode)
        files = [
            {"source_file": f"source/{index}.txt", **({} if kind is None else {"source_kind": kind})}
            for index, kind in enumerate(kinds, start=1)
        ]
        pm.update_project("demo", lambda project: project.__setitem__("whole_source_files", files))
        for index in range(1, len(kinds) + 1):
            _write(pm.get_project_path("demo") / "source" / f"{index}.txt", f"源文本内容{index}")

        backend = _FakeTextBackend()

        async def _fake_create_backend(*args, **kwargs):
            return backend, SimpleNamespace(
                provider_id="gemini-aistudio", max_output_tokens=None, is_custom=False, reasoning_effort=None
            )

        monkeypatch.setattr("lib.backends.text_generator.resolve_and_assemble_text", _fake_create_backend)
        await pm.generate_overview("demo")

        expected_source = "\n\n".join(f"--- {index}.txt ---\n源文本内容{index}" for index in range(1, len(kinds) + 1))
        assert backend.last_request is not None
        assert backend.last_request.prompt == build_overview_prompt(expected_source, source_kind=expected)


async def test_generate_overview_raises_on_non_utf8_source(tmp_path):
    import random

    from lib.script.source_loader.errors import SourceDecodeError

    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo")
    bad = pm.get_project_path("demo") / "source" / "broken.txt"
    pm.update_project("demo", lambda p: p.update(whole_source_files=[{"source_file": "source/broken.txt"}]))
    bad.write_bytes(random.Random(42).randbytes(4000))

    with pytest.raises(SourceDecodeError) as exc_info:
        await pm.generate_overview("demo")
    assert exc_info.value.filename == "broken.txt"
