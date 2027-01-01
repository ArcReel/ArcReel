"""资产合并命令：真实 ProjectManager 走 扫描 → 校验 → 落盘，以 dry_run 报告与执行后的项目状态断言。"""

import json
from pathlib import Path
from typing import Any

import pytest

from lib.artifacts.artifact_activation import register_current_artifact
from lib.artifacts.artifact_currency import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import (
    ArtifactKey,
    ArtifactStatus,
    ProjectArtifactManifestAdapter,
    compose_video_artifact_basis,
)
from lib.artifacts.version_manager import MANUAL_UPLOAD_VERSION_SOURCE, VersionManager
from lib.artifacts.video_artifact_facts import VideoArtifactCurrencyFacts
from lib.artifacts.video_visual_provenance import resolve_video_aspect_ratio
from lib.artifacts.visual_artifact_provenance import (
    GridStoryboardVisual,
    VisualReference,
    build_grid_member_storyboard_visual_basis,
    build_reference_video_artifact_visual_basis,
)
from lib.infra.json_io import atomic_write_json, load_json_or_none
from lib.project.asset_derivatives import derivative_artifact_key
from lib.project.asset_merge import AssetMergeEpisodeImpact
from lib.project.project_manager import ProjectManager
from lib.script.grid.models import GridGeneration, ReferenceImage, build_frame_chain
from lib.script.reference_video.request_projection import (
    FilesystemReferenceAssets,
    hydrate_reference_assets,
    resolve_reference_assets,
    unit_reference_declarations,
)
from lib.speech.speech_artifact_provenance import build_video_duration_basis, build_video_speech_basis
from lib.speech.speech_composition import admit_script_unit
from tests.factories import export_exchange_history
from tests.integration.project_samples import copy_projects

PROJECT = "demo"


@pytest.fixture
def pm(tmp_path: Path) -> ProjectManager:
    manager = ProjectManager(str(tmp_path))
    manager.create_project(PROJECT)
    manager.create_project_metadata(PROJECT, "Demo", "Anime", "narration")
    manager.upsert_assets(
        PROJECT,
        "characters",
        {
            "王建国": {"description": "五十岁的杂货店老板", "aliases": ["王老板"]},
            "老王": {"description": "街坊口中的杂货店老王", "aliases": ["王叔"]},
        },
    )
    manager.upsert_assets(PROJECT, "scenes", {"杂货店": {"description": "街角的小店"}})
    return manager


def _narration_script() -> dict[str, Any]:
    return {
        "episode": 1,
        "title": "开张",
        "content_mode": "narration",
        "summary": "摘要",
        "novel": {"title": "小说", "chapter": "第一章"},
        "segments": [
            {
                "segment_id": "E1S01",
                "duration_seconds": 4,
                "novel_text": "原文",
                "characters_in_segment": ["老王", "王建国"],
                "scenes": ["杂货店"],
                "props": [],
                "image_prompt": "@[老王] 推开 @[杂货店] 的门",
                "video_prompt": '推门 <say who="老王">开张了</say>',
            }
        ],
    }


def _reference_script() -> dict[str, Any]:
    return {
        "episode": 2,
        "title": "进货",
        "content_mode": "narration",
        "summary": "摘要",
        "novel": {"title": "小说", "chapter": "第二章"},
        "video_units": [
            {
                "unit_id": "E2U1",
                "text": '@[老王] 走进 @[杂货店]\n<say who="老王">今天进货</say>',
                "duration_seconds": 8,
            }
        ],
    }


def _script(pm: ProjectManager, episode: int) -> dict[str, Any]:
    return pm.load_script(PROJECT, f"episode_{episode}.json")


class TestMergeIntoAsset:
    def test_merging_rewrites_every_reference_and_records_the_merged_names_as_aliases(self, pm: ProjectManager) -> None:
        pm.save_script(PROJECT, _narration_script(), "episode_1.json")
        pm.save_script(PROJECT, _reference_script(), "episode_2.json")
        pm.merge_asset(PROJECT, "characters", "老王", "王建国")

        project = pm.load_project(PROJECT)
        assert "老王" not in project["characters"]
        kept = project["characters"]["王建国"]
        assert kept["description"] == "五十岁的杂货店老板"
        assert kept["aliases"] == ["王老板", "老王", "王叔"]
        segment = _script(pm, 1)["segments"][0]
        assert segment["characters_in_segment"] == ["王建国"]
        assert segment["image_prompt"] == "@[王建国] 推开 @[杂货店] 的门"
        assert segment["video_prompt"] == '推门 <say who="王建国">开张了</say>'
        assert _script(pm, 2)["video_units"][0]["text"] == '@[王建国] 走进 @[杂货店]\n<say who="王建国">今天进货</say>'

    def test_dry_run_reports_per_episode_without_writing_and_matches_the_execution(self, pm: ProjectManager) -> None:
        pm.save_script(PROJECT, _narration_script(), "episode_1.json")
        pm.save_script(PROJECT, _reference_script(), "episode_2.json")
        project_before = pm.load_project(PROJECT)

        preview = pm.merge_asset(PROJECT, "characters", "老王", "王建国", dry_run=True)

        assert preview.dry_run is True
        assert preview.aliases_added == ("老王", "王叔")
        assert preview.episodes == (
            AssetMergeEpisodeImpact(episode=1, script=1, prompt_text=2),
            AssetMergeEpisodeImpact(episode=2, prompt_text=2),
        )
        assert pm.load_project(PROJECT) == project_before
        assert _script(pm, 1)["segments"][0]["characters_in_segment"] == ["老王", "王建国"]

        executed = pm.merge_asset(PROJECT, "characters", "老王", "王建国")

        assert executed.dry_run is False
        assert (executed.episodes, executed.aliases_added) == (preview.episodes, preview.aliases_added)


def _drama_script() -> dict[str, Any]:
    return {
        "episode": 1,
        "title": "夜访",
        "content_mode": "drama",
        "summary": "摘要",
        "novel": {"title": "小说", "chapter": "第一章"},
        "scenes": [
            {
                "scene_id": "E1S01",
                "duration_seconds": 8,
                "scene_type": "剧情",
                "characters_in_scene": ["黑衣人"],
                "scenes": ["杂货店"],
                "props": [],
                "image_prompt": "@[黑衣人] 立在 @[杂货店] 门外",
                "video_prompt": '抬头 <say who="黑衣人">站住</say>',
            }
        ],
    }


class TestMergeAsDerivative:
    @pytest.fixture
    def stranger(self, pm: ProjectManager) -> ProjectManager:
        pm.upsert_assets(PROJECT, "characters", {"黑衣人": {"description": "一身黑衣，斗笠遮面", "aliases": ["怪客"]}})
        return pm

    def test_visual_references_point_at_the_derivative_and_speakers_at_the_base(self, stranger: ProjectManager) -> None:
        stranger.save_script(PROJECT, _drama_script(), "episode_1.json")
        reference = _reference_script()
        reference["video_units"][0]["text"] = '@[黑衣人] 现身\n<say who="黑衣人">把货交出来</say>'
        stranger.save_script(PROJECT, reference, "episode_2.json")

        report = stranger.merge_asset(PROJECT, "characters", "黑衣人", "王建国", as_derivative=True)

        assert report.derivative_created == "黑衣人"
        assert report.aliases_added == ()
        kept = stranger.load_project(PROJECT)["characters"]["王建国"]
        assert kept["aliases"] == ["王老板"]
        assert kept["derivatives"] == {"黑衣人": {"description": "一身黑衣，斗笠遮面", "character_sheet": ""}}
        scene = _script(stranger, 1)["scenes"][0]
        assert scene["characters_in_scene"] == ["王建国/黑衣人"]
        assert scene["video_prompt"] == '抬头 <say who="王建国">站住</say>'
        assert scene["image_prompt"] == "@[王建国/黑衣人] 立在 @[杂货店] 门外"
        assert _script(stranger, 2)["video_units"][0]["text"] == (
            '@[王建国/黑衣人] 现身\n<say who="王建国">把货交出来</say>'
        )


def test_scene_merge_moves_views_and_folds_existing_views_without_changing_their_description(pm):
    pm.upsert_assets(
        PROJECT,
        "scenes",
        {
            "杂货店": {"derivatives": {"门口": {"description": "面朝街道"}}},
            "柜台": {
                "description": "柜台特写",
                "derivatives": {"门口": {"description": "旧门口"}, "反打": {"description": "面朝店内"}},
            },
        },
    )
    script = _narration_script()
    segment = script["segments"][0]
    segment.update(scenes=["柜台", "柜台/门口", "柜台/反打"], image_prompt="@[柜台] @[柜台/门口] @[柜台/反打]")
    pm.save_script(PROJECT, script, "episode_1.json")
    report = pm.merge_asset(PROJECT, "scenes", "柜台", "杂货店", as_derivative=True)
    assert report.derivatives_folded == ("门口",)
    assert report.derivatives_moved == ("反打",)
    views = pm.load_project(PROJECT)["scenes"]["杂货店"]["derivatives"]
    assert views["门口"]["description"] == "面朝街道"
    assert views["柜台"] == {"description": "柜台特写", "scene_sheet": ""}
    assert views["反打"]["description"] == "面朝店内"
    rewritten = _script(pm, 1)["segments"][0]
    assert rewritten["scenes"] == ["杂货店/柜台", "杂货店/门口", "杂货店/反打"]
    assert rewritten["image_prompt"] == "@[杂货店/柜台] @[杂货店/门口] @[杂货店/反打]"


_ALICE_COAT = {"description": "旧大衣", "character_sheet": "characters/derivatives/Alice/coat.png"}


class TestMergeFoldsCaseOnlyDerivatives:
    """衍生名只差大小写即视为同一衍生：并入保留方已有的那条，引用改写到它的名字。"""

    @pytest.fixture
    def cast(self, pm: ProjectManager) -> ProjectManager:
        pm.upsert_assets(PROJECT, "characters", {"Alice": {"description": "红发"}, "Bob": {"description": "黑衣"}})

        def _derivatives(project: dict[str, Any]) -> None:
            project["characters"]["Alice"]["derivatives"] = {"coat": dict(_ALICE_COAT)}
            project["characters"]["Bob"]["derivatives"] = {
                "Coat": {"description": "新大衣", "character_sheet": ""},
                "Hat": {"description": "礼帽", "character_sheet": ""},
            }

        pm.update_project(PROJECT, _derivatives)
        return pm

    @staticmethod
    def _save(pm: ProjectManager, cast: list[str], scene: str) -> None:
        script = _narration_script()
        segment = script["segments"][0]
        segment["characters_in_segment"] = cast
        segment["image_prompt"] = scene
        segment["video_prompt"] = "推门"
        pm.save_script(PROJECT, script, "episode_1.json")

    def test_the_merged_asset_derivatives_fold_into_the_derivative_it_becomes(self, cast: ProjectManager) -> None:
        def _own_variant(project: dict[str, Any]) -> None:
            project["characters"]["Alice"]["derivatives"] = {}
            project["characters"]["Bob"]["derivatives"] = {"bob": {"description": "便服", "character_sheet": ""}}

        cast.update_project(PROJECT, _own_variant)
        self._save(cast, ["Bob", "Bob/bob"], "@[Bob] 换上 @[Bob/bob]")

        report = cast.merge_asset(PROJECT, "characters", "Bob", "Alice", as_derivative=True)

        assert (report.derivative_created, report.derivatives_folded) == ("Bob", ("bob",))
        assert list(cast.load_project(PROJECT)["characters"]["Alice"]["derivatives"]) == ["Bob"]
        segment = _script(cast, 1)["segments"][0]
        assert segment["characters_in_segment"] == ["Alice/Bob"]
        assert segment["image_prompt"] == "@[Alice/Bob] 换上 @[Alice/Bob]"


def _write_artifact(project_dir: Path, relative_path: str) -> Path:
    path = project_dir / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(relative_path.encode("utf-8"))
    return path


def _claim_reference_video(projects: ProjectManager, episode: int, unit: dict[str, Any]) -> None:
    project_dir = projects.get_project_path(PROJECT)
    project = projects.load_project(PROJECT)
    hydration = hydrate_reference_assets(
        unit_reference_declarations(project, unit),
        resolve_reference_assets(project, project_dir, unit),
        FilesystemReferenceAssets(project_dir),
    )
    assert not hydration.missing
    visual = build_reference_video_artifact_visual_basis(
        unit=unit,
        request_assets=hydration.available,
        style=project.get("style"),
        style_description=project.get("style_description", ""),
        aspect_ratio=resolve_video_aspect_ratio(project),
    )
    speech = build_video_speech_basis(admit_script_unit("video_units", unit).preparation)
    duration = build_video_duration_basis(4)
    currency = VideoArtifactCurrencyFacts(
        episode=episode,
        request_duration_seconds=4,
        visual_basis=visual,
        speech_basis=speech,
        duration_basis=duration,
        video_basis=compose_video_artifact_basis(visual=visual, speech=speech, duration=duration),
        voice_style_speakers=(),
        duration_tiers=(4,),
        reference_image_limit=None,
        parent_version=0,
    )
    path = _write_artifact(project_dir, unit["generated_assets"]["video_clip"])
    VersionManager(project_dir).add_version(
        "reference_videos",
        unit["unit_id"],
        unit["text"],
        source_file=path,
        artifact_video_currency=currency.to_dict(),
        execution_checkpoint_schema_version=3,
        execution_duration_seconds=4,
        execution_request_digest="a" * 64,
        execution_script_file=f"scripts/episode_{episode}.json",
        execution_provider_media=[],
        execution_narration={"delivery": "post_production"},
    )
    register_current_artifact(project_dir, ArtifactKey.episode_video(episode, unit["unit_id"]))


def _write_episode(projects: ProjectManager, episode: int, script: dict[str, Any]) -> None:
    scripts = projects.get_project_path(PROJECT) / "scripts"
    scripts.mkdir(exist_ok=True)
    (scripts / f"episode_{episode}.json").write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    projects.add_episode(PROJECT, episode, f"第{episode}集", f"scripts/episode_{episode}.json")


def _segment(segment_id: str, cast: list[str], *, generated: bool = True) -> dict[str, Any]:
    assets = {"storyboard_image": f"storyboards/scene_{segment_id}.png"} if generated else {}
    return {
        "segment_id": segment_id,
        "novel_text": "店里来了客人",
        "image_prompt": "店里来了客人",
        "characters_in_segment": cast,
        "generated_assets": assets,
    }


def _unit(unit_id: str, text: str) -> dict[str, Any]:
    return {
        "unit_id": unit_id,
        "text": text,
        "duration_seconds": 4,
        "generated_assets": {"video_clip": f"reference_videos/{unit_id}.mp4"},
    }


class TestMergeWithProducedArtifacts:
    """产物文件、输入依据与版本记录均落盘，现行与过期由真实产物清单判定。"""

    @pytest.fixture(scope="class")
    @classmethod
    def produced_template(cls, tmp_path_factory: pytest.TempPathFactory) -> Path:
        projects = ProjectManager(tmp_path_factory.mktemp("produced"))
        projects.create_project(PROJECT)
        projects.create_project_metadata(PROJECT, "Demo")
        projects.add_character(PROJECT, "王建国", "五十岁的杂货店老板")
        projects.add_character(PROJECT, "老王", "街坊口中的杂货店老王", voice_style="沙哑")
        project_dir = projects.get_project_path(PROJECT)

        def _derivatives(project: dict[str, Any]) -> None:
            project["characters"]["老王"]["derivatives"] = {
                "战损": {"description": "衣服破损", "character_sheet": "characters/derivatives/老王/战损.png"},
                "便装": {"description": "汗衫", "character_sheet": "characters/derivatives/老王/便装.png"},
            }
            project["characters"]["王建国"]["derivatives"] = {
                "便装": {"description": "旧衬衫", "character_sheet": "characters/derivatives/王建国/便装.png"},
            }
            project["characters"]["老王"]["reference_image"] = "characters/refs/老王.png"
            project["characters"]["老王"]["reference_audio"] = "characters/refs_audio/老王.wav"

        projects.update_project(PROJECT, _derivatives)
        _write_artifact(project_dir, "characters/refs/老王.png")
        _write_artifact(project_dir, "characters/refs_audio/老王.wav")
        for name in ("王建国", "老王"):
            relative_path = f"characters/{name}.png"
            sheet = _write_artifact(project_dir, relative_path)
            projects.update_project_character_sheet(PROJECT, name, relative_path)
            VersionManager(project_dir).add_version("characters", name, "资产图", source_file=sheet)
            register_current_artifact(project_dir, ArtifactKey.asset_sheet("character", name))
        for owner, derivative in (("老王", "战损"), ("老王", "便装"), ("王建国", "便装")):
            _write_artifact(project_dir, f"characters/derivatives/{owner}/{derivative}.png")
            register_current_artifact(project_dir, derivative_artifact_key("character", owner, derivative))

        _write_episode(
            projects,
            1,
            {
                "episode": 1,
                "segments": [
                    _segment("E1S01", ["老王"]),
                    _segment("E1S02", ["王建国"]),
                    _segment("E1S03", ["老王/战损"]),
                    _segment("E1S04", ["老王"], generated=False),
                ],
            },
        )
        for resource_id in ("E1S01", "E1S02", "E1S03"):
            _write_artifact(project_dir, f"storyboards/scene_{resource_id}.png")
            register_current_artifact(project_dir, ArtifactKey.episode_storyboard(1, resource_id))
        units = [
            _unit("E2U1", "@[老王] 推门"),
            _unit("E2U2", "@[王建国] 等候"),
            _unit("E2U3", '@[王建国] 点头\n<say who="老王">来两斤米</say>'),
        ]
        _write_episode(projects, 2, {"episode": 2, "video_units": units})
        for unit in units:
            _claim_reference_video(projects, 2, unit)
        return projects.projects_dir

    @pytest.fixture
    def produced(self, tmp_path: Path, produced_template: Path) -> ProjectManager:
        return copy_projects(produced_template, tmp_path / "projects")

    @staticmethod
    def _current(projects: ProjectManager, key: ArtifactKey, artifact_path: str) -> bool:
        resolver = ArtifactCurrencyResolver(projects.get_project_path(PROJECT))
        return resolver.compare(key, artifact_path=artifact_path).status is ArtifactStatus.CURRENT

    def test_the_report_counts_exactly_the_artifacts_the_merge_outdates(self, produced: ProjectManager) -> None:
        preview = produced.merge_asset(PROJECT, "characters", "老王", "王建国", dry_run=True)

        assert [(item.episode, item.storyboards, item.videos) for item in preview.episodes] == [(1, 1, 0), (2, 0, 2)]

        produced.merge_asset(PROJECT, "characters", "老王", "王建国")

        storyboards = {
            resource_id: self._current(
                produced, ArtifactKey.episode_storyboard(1, resource_id), f"storyboards/scene_{resource_id}.png"
            )
            for resource_id in ("E1S01", "E1S02", "E1S03")
        }
        videos = {
            unit_id: self._current(produced, ArtifactKey.episode_video(2, unit_id), f"reference_videos/{unit_id}.mp4")
            for unit_id in ("E2U1", "E2U2", "E2U3")
        }
        assert storyboards == {"E1S01": False, "E1S02": True, "E1S03": True}
        assert videos == {"E2U1": False, "E2U2": True, "E2U3": False}

    def test_a_selected_uploaded_video_is_not_counted_as_outdated(self, produced: ProjectManager) -> None:
        """选中手动上传的视频只由上传字节决定时效：合并换了它的画面引用和说话人，预览也不计入。"""
        project_dir = produced.get_project_path(PROJECT)
        for unit_id in ("E2U1", "E2U3"):
            staged = project_dir / f".{unit_id}.upload.mp4"
            staged.write_bytes(f"uploaded-{unit_id}".encode())
            VersionManager(project_dir).commit_staged_version(
                "reference_videos",
                unit_id,
                "",
                staged_file=staged,
                current_file=project_dir / f"reference_videos/{unit_id}.mp4",
                source=MANUAL_UPLOAD_VERSION_SOURCE,
            )
            register_current_artifact(project_dir, ArtifactKey.episode_video(2, unit_id))
        preview = produced.merge_asset(PROJECT, "characters", "老王", "王建国", dry_run=True)
        produced.merge_asset(PROJECT, "characters", "老王", "王建国")

        actual = [
            self._current(produced, ArtifactKey.episode_video(2, unit_id), f"reference_videos/{unit_id}.mp4")
            for unit_id in ("E2U1", "E2U2", "E2U3")
        ]
        assert actual == [True, True, True]
        assert preview.episodes[-1].episode == 2
        assert preview.episodes[-1].videos == 0

    _GRID_ID = "grid_123456789abc"

    def _split_storyboard(self, produced: ProjectManager, scene_ids: list[str], references: list[str]) -> None:
        project_dir = produced.get_project_path(PROJECT)
        grid_id = self._GRID_ID
        items = {item["segment_id"]: item for item in _script(produced, 1)["segments"]}
        members = [
            GridStoryboardVisual(sid, items[sid]["image_prompt"], items[sid].get("video_prompt")) for sid in scene_ids
        ]
        images = [
            ReferenceImage(path=f"characters/derivatives/{name}.png", name=name, ref_type="character")
            for name in references
        ]
        grid = GridGeneration(
            id=grid_id,
            episode=1,
            script_file="episode_1.json",
            scene_ids=scene_ids,
            grid_image_path=f"grids/{grid_id}.png",
            rows=2,
            cols=2,
            cell_count=4,
            frame_chain=build_frame_chain(scene_ids, 2, 2),
            status="completed",
            prompt="grid",
            provider="provider",
            model="model",
            grid_size="grid_4",
            created_at="2026-01-01T00:00:00Z",
            split_at="2026-01-01T00:01:00Z",
            video_aspect_ratio="9:16",
            reference_images=images,
        )
        atomic_write_json(project_dir / "grids" / f"{grid_id}.json", grid.to_dict())
        composite = _write_artifact(project_dir, f"grids/{grid_id}.png")
        register_current_artifact(project_dir, ArtifactKey.episode_grid(1, grid_id))
        versions = VersionManager(project_dir)
        project = produced.load_project(PROJECT)
        for index, sid in enumerate(scene_ids):
            basis = build_grid_member_storyboard_visual_basis(
                group_id=grid_id,
                members=members,
                cell_index=index,
                composite_image=composite,
                rows=grid.rows,
                columns=grid.cols,
                style=project.get("style") or "",
                member_aspect_ratio="9:16",
                references=[
                    VisualReference(project_dir / image.path, "asset_sheet", image.ref_type, image.name, "sheet")
                    for image in images
                ],
            )
            versions.add_version(
                "storyboards",
                sid,
                "",
                source_file=project_dir / f"storyboards/scene_{sid}.png",
                source="grid_split",
                artifact_image_basis=basis.to_evidence_dict(),
            )
            key = ArtifactKey.episode_storyboard(1, sid)
            register_current_artifact(project_dir, key)
            assert ArtifactCurrencyResolver(project_dir).resolve_basis(key) == basis
        assert self._grid_currency(produced) == (True, True)

    def _grid_currency(self, produced: ProjectManager) -> tuple[bool, bool]:
        return (
            self._current(produced, ArtifactKey.episode_grid(1, self._GRID_ID), f"grids/{self._GRID_ID}.png"),
            self._current(produced, ArtifactKey.episode_storyboard(1, "E1S03"), "storyboards/scene_E1S03.png"),
        )

    @pytest.mark.parametrize("legacy_history", [False, True])
    def test_a_grid_on_a_moved_derivative_stays_current(self, produced: ProjectManager, legacy_history: bool) -> None:
        """衍生连图迁到保留方名下，宫格记录随之改写名字与路径：宫格与切格分镜保持现行，预览不计入。"""
        self._split_storyboard(produced, ["E1S03"], ["老王/战损"])
        if legacy_history:
            export_exchange_history(produced.get_project_path(PROJECT))

        preview = produced.merge_asset(PROJECT, "characters", "老王", "王建国", dry_run=True)
        produced.merge_asset(PROJECT, "characters", "老王", "王建国")

        assert (preview.episodes[0].episode, preview.episodes[0].storyboards) == (1, 1)
        assert self._grid_currency(produced) == (True, True)
        record = load_json_or_none(produced.get_project_path(PROJECT) / "grids" / f"{self._GRID_ID}.json")
        assert record["reference_images"] == [
            {"path": "characters/derivatives/王建国/战损.png", "name": "王建国/战损", "ref_type": "character"}
        ]

    @pytest.mark.parametrize("uploaded_cell", [False, True])
    @pytest.mark.parametrize("script_still_references_source", [True, False])
    def test_a_lost_shared_grid_reference_outdates_every_split_storyboard(
        self, produced: ProjectManager, script_still_references_source: bool, uploaded_cell: bool
    ) -> None:
        """选中手动上传的格子按上传字节判定时效：宫格丢了共享参考图也保持现行，预览不计入。"""
        project_dir = produced.get_project_path(PROJECT)
        script = _script(produced, 1)
        script["segments"][1]["characters_in_segment"] = ["老王/便装"]
        if not script_still_references_source:
            for segment in script["segments"]:
                segment["characters_in_segment"] = ["王建国"]
        _write_episode(produced, 1, script)
        self._split_storyboard(produced, ["E1S02", "E1S03"], ["老王/战损", "老王/便装"])
        if uploaded_cell:
            staged = project_dir / ".E1S03.upload.png"
            staged.write_bytes(b"uploaded-cell")
            VersionManager(project_dir).commit_staged_version(
                "storyboards",
                "E1S03",
                "",
                staged_file=staged,
                current_file=project_dir / "storyboards/scene_E1S03.png",
                source=MANUAL_UPLOAD_VERSION_SOURCE,
            )
        for resource_id in ("E1S01", "E1S02", "E1S03"):
            register_current_artifact(project_dir, ArtifactKey.episode_storyboard(1, resource_id))

        preview = produced.merge_asset(PROJECT, "characters", "老王", "王建国", dry_run=True)
        produced.merge_asset(PROJECT, "characters", "老王", "王建国")

        actual = [
            self._current(
                produced, ArtifactKey.episode_storyboard(1, resource_id), f"storyboards/scene_{resource_id}.png"
            )
            for resource_id in ("E1S01", "E1S02", "E1S03")
        ]
        assert actual == [not script_still_references_source, False, uploaded_cell]
        assert preview.episodes[0].storyboards == actual.count(False)

    def test_the_merged_asset_keeps_no_sheet_history_voice_or_uploads(self, produced: ProjectManager) -> None:
        project_dir = produced.get_project_path(PROJECT)

        produced.merge_asset(PROJECT, "characters", "老王", "王建国")

        assert "老王" not in produced.load_project(PROJECT)["characters"]
        assert (
            ProjectArtifactManifestAdapter(project_dir).get_entry(ArtifactKey.asset_sheet("character", "老王")) is None
        )
        assert VersionManager(project_dir).get_versions("characters", "老王")["versions"] == []
        for relative_path in ("characters/老王.png", "characters/refs/老王.png", "characters/refs_audio/老王.wav"):
            assert not (project_dir / relative_path).exists()
        assert self._current(produced, ArtifactKey.asset_sheet("character", "王建国"), "characters/王建国.png")
