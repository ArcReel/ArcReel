import json
from pathlib import Path

import pytest

from lib.project.data_validator import (
    DataValidator,
    validate_episode,
)


def _write_json(path: Path, payload: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _project_payload(content_mode: str = "narration") -> dict:
    return {
        "title": "Demo",
        "content_mode": content_mode,
        "generation_mode": "storyboard",
        "style": "Anime",
        "characters": {
            "姜月茴": {"description": "女主"},
        },
        "scenes": {
            "古宅": {"description": "废弃古宅，阴暗潮湿"},
        },
        "props": {
            "玉佩": {"description": "关键道具"},
        },
    }


class TestDataValidator:
    def test_validate_project_reports_missing_and_invalid_fields(self, tmp_path):
        project_dir = tmp_path / "projects" / "demo"
        _write_json(
            project_dir / "project.json",
            {
                "content_mode": "invalid",
                "style": "",
                "characters": {"A": []},
                "scenes": {
                    "X": {"description": ""},
                },
                "props": {
                    "Y": {"description": ""},
                },
            },
        )

        result = DataValidator(projects_dir=str(tmp_path / "projects")).validate_project("demo")

        assert not result.valid
        assert any("缺少必填字段：title" in error for error in result.errors)
        assert any("content_mode" in error for error in result.errors)
        assert any("角色 'A' 数据格式错误" in error for error in result.errors)
        assert not any("场景 'X'" in error for error in result.errors)
        assert not any("道具 'Y'" in error for error in result.errors)

    def test_validate_episode_reports_invalid_references_and_fields(self, tmp_path):
        project_dir = tmp_path / "projects" / "demo"
        _write_json(project_dir / "project.json", _project_payload("narration"))
        _write_json(
            project_dir / "scripts" / "episode_1.json",
            {
                "episode": "bad",
                "title": "",
                "content_mode": "narration",
                "segments": [
                    {
                        "segment_id": "bad-id",
                        "duration_seconds": 5,
                        "novel_text": "",
                        "characters_in_segment": ["未知角色"],
                        "scenes": ["未知场景"],
                        "props": ["未知道具"],
                        "image_prompt": "",
                        "video_prompt": "",
                    }
                ],
            },
        )

        result = DataValidator(projects_dir=str(tmp_path / "projects")).validate_episode("demo", "episode_1.json")

        assert not result.valid
        assert any("episode (整数)" in error for error in result.errors)
        assert any("segment_id 格式错误" in error for error in result.errors)
        assert not any("duration_seconds 值无效" in error for error in result.errors)
        assert any("不存在于 project.json 的角色" in error for error in result.errors)
        assert any("不存在于 project.json 的场景" in error for error in result.errors)
        assert any("不存在于 project.json 的道具" in error for error in result.errors)

    def _drama_episode_with_scene(self, tmp_path, scene_extra: dict, project_extra: dict | None = None):
        project_dir = tmp_path / "projects" / "demo"
        project = _project_payload("drama")
        project.update(project_extra or {})
        _write_json(project_dir / "project.json", project)
        scene = {
            "scene_id": "E2S01",
            "duration_seconds": 8,
            "characters_in_scene": ["姜月茴"],
            "scenes": ["古宅"],
            "props": ["玉佩"],
            "image_prompt": "img",
            "video_prompt": "vid",
        }
        scene.update(scene_extra)
        _write_json(
            project_dir / "scripts" / "episode_2.json",
            {"episode": 2, "title": "第二集", "content_mode": "drama", "scenes": [scene]},
        )
        return validate_episode("demo", "episode_2.json", projects_dir=str(tmp_path / "projects"))

    @pytest.mark.parametrize(
        ("scene_extra", "expected_field"),
        [
            pytest.param({"utterances": []}, "utterances", id="empty_utterances_list"),
            pytest.param({"utterances": "这不是数组"}, "utterances", id="non_list_utterances"),
            pytest.param(
                {"utterances": [{"kind": "dialogue", "speaker": "姜月茴", "text": "你好"}]},
                "utterances",
                id="legacy_dialogue_utterances",
            ),
            pytest.param({"voiceover": ["列表旁白"]}, "voiceover", id="legacy_voiceover_list"),
        ],
    )
    def test_validate_episode_drama_rejects_legacy_utterances_and_non_string_voiceover(
        self, tmp_path, scene_extra, expected_field
    ):
        result = self._drama_episode_with_scene(tmp_path, scene_extra)
        assert not result.valid
        assert any(expected_field in error for error in result.errors)

    def test_validate_episode_drama_speech_overflow_uses_project_speech_rate(self, tmp_path):
        line = "台词" * 60
        scene = {
            "duration_seconds": 8,
            "video_prompt": f'镜头推近 <say who="姜月茴">{line}</say>',
        }
        slow = self._drama_episode_with_scene(tmp_path / "slow", scene)
        assert any("说话时长" in w for w in slow.warnings)
        fast = self._drama_episode_with_scene(tmp_path / "fast", scene, {"speech_rate_units_per_second": 20})
        assert not any("说话时长" in w for w in fast.warnings)

    def test_validate_episode_malformed_segment_ref_reports_error_not_typeerror(self, tmp_path):
        """segments[*].scenes 混入 dict 等不可哈希元素时（``_validate_segment_refs`` 的比对分支），
        须走校验失败分支而非因集合运算崩溃——episode JSON 来自外部文件，脏数据必须报错而不是
        让 validate_episode 直接抛异常。"""
        project_dir = tmp_path / "projects" / "demo"
        _write_json(project_dir / "project.json", _project_payload("narration"))
        _write_json(
            project_dir / "scripts" / "episode_1.json",
            {
                "episode": 1,
                "title": "第一集",
                "content_mode": "narration",
                "segments": [
                    {
                        "segment_id": "E1S01",
                        "duration_seconds": 5,
                        "novel_text": "text",
                        "characters_in_segment": ["姜月茴"],
                        "scenes": [{"malformed": True}],
                        "props": [],
                        "image_prompt": "img",
                        "video_prompt": "vid",
                    }
                ],
            },
        )

        result = DataValidator(projects_dir=str(tmp_path / "projects")).validate_episode("demo", "episode_1.json")
        assert not result.valid
        assert any("不存在于 project.json 的场景" in error for error in result.errors)


class TestDerivativeReferences:
    """``characters_in_*`` 接受 ``角色/衍生``：有效引用集合与正文引用同一份（ADR 0006）。"""

    @staticmethod
    def _episode(character_reference: str) -> dict:
        return {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "segments": [
                {
                    "segment_id": "E1S01",
                    "duration_seconds": 8,
                    "novel_text": "原文",
                    "characters_in_segment": [character_reference],
                    "scenes": ["古宅"],
                    "props": ["玉佩"],
                    "image_prompt": "img",
                    "video_prompt": "vid",
                }
            ],
        }

    def _validate(self, tmp_path, character_reference: str):
        project_dir = tmp_path / "projects" / "demo"
        payload = _project_payload()
        payload["characters"]["姜月茴"]["derivatives"] = {"劲装": {"description": "换上劲装", "character_sheet": ""}}
        _write_json(project_dir / "project.json", payload)
        _write_json(project_dir / "scripts" / "episode_1.json", self._episode(character_reference))

        return DataValidator(projects_dir=str(tmp_path / "projects")).validate_episode("demo", "episode_1.json")

    def test_scene_view_requires_string_sheet_and_must_be_registered(self, tmp_path):
        project = _project_payload()
        view = {"description": "从屋内朝门口拍", "scene_sheet": ""}
        project["scenes"]["古宅"]["derivatives"] = {"反打": view}
        directory = tmp_path / "demo"
        validator = DataValidator(projects_dir=str(tmp_path))
        _write_json(directory / "project.json", project)
        episode = self._episode("姜月茴")
        segment = episode["segments"][0]
        segment["scenes"] = ["古宅/反打"]
        _write_json(directory / "scripts/episode_1.json", episode)
        assert validator.validate_episode("demo", "episode_1.json").valid
        segment["scenes"] = ["古宅/未登记"]
        _write_json(directory / "scripts/episode_1.json", episode)
        assert not validator.validate_episode("demo", "episode_1.json").valid
        view["scene_sheet"] = []
        result = validator.validate_project_payload(project)
        assert any("古宅/反打" in error and "scene_sheet" in error for error in result.errors)

    def test_registered_derivative_accepted(self, tmp_path):
        assert self._validate(tmp_path, "姜月茴/劲装").valid

    def test_unregistered_derivative_rejected(self, tmp_path):
        result = self._validate(tmp_path, "姜月茴/夜行衣")

        assert not result.valid
        assert any("不存在于 project.json 的角色" in error for error in result.errors)


class TestEpisodeFields:
    """分集账本字段：全部可缺失（该集无位置记录），存在时按 lib.episode.source_text 模型校验形状。"""

    def _validate(self, tmp_path, episode_entry=None, whole_source_files="__absent__"):
        payload = _project_payload()
        if episode_entry is not None:
            payload["episodes"] = [episode_entry]
        if whole_source_files != "__absent__":
            payload["whole_source_files"] = whole_source_files
        _write_json(tmp_path / "projects" / "demo" / "project.json", payload)
        return DataValidator(projects_dir=str(tmp_path / "projects")).validate_project("demo")

    def _entry(self, **ledger_fields):
        return {"episode": 1, "title": "开端", "script_file": "scripts/episode_1.json", **ledger_fields}

    @pytest.mark.parametrize(
        "item",
        [
            {"source_file": "/etc/passwd"},
            {"source_file": "source/nested/a.txt"},
            {"source_file": "source/episode_1.txt"},
            {"source_file": "source/cover.png"},
            "source/novel.txt",
        ],
    )
    def test_invalid_whole_source_file_rejected(self, tmp_path, item):
        result = self._validate(tmp_path, whole_source_files=[item])
        assert any("whole_source_files[0]" in e for e in result.errors)

    def test_unhashable_source_origin_is_reported_not_raised(self, tmp_path):
        result = self._validate(
            tmp_path,
            self._entry(source_origin=["own"], source_range={"source_file": "source/novel.txt", "start": 0, "end": 1}),
        )
        assert any("source_origin" in e for e in result.errors)

    def test_tree_validation_traversal_still_rejected_for_ledgered_entry(self, tmp_path):
        """missing_ok 只豁免「文件不存在」，路径越界对账本条目照常拒绝。"""
        payload = _project_payload()
        payload["episodes"] = [
            {
                "episode": 1,
                "title": "",
                "script_file": "../outside.json",
                "ledger_status": "planned",
            }
        ]
        _write_json(tmp_path / "projects" / "demo" / "project.json", payload)
        result = DataValidator(projects_dir=str(tmp_path / "projects")).validate_project_tree(
            tmp_path / "projects" / "demo"
        )
        assert any("越界" in e for e in result.errors)

    def test_tree_validation_reference_audio_rejects_path_traversal(self, tmp_path):
        payload = _project_payload()
        payload["characters"]["姜月茴"]["reference_audio"] = "../outside.wav"
        _write_json(tmp_path / "projects" / "demo" / "project.json", payload)

        result = DataValidator(projects_dir=str(tmp_path / "projects")).validate_project_tree(
            tmp_path / "projects" / "demo"
        )
        assert any("reference_audio" in e and "越界" in e for e in result.errors)


def _ad_project_payload(**overrides) -> dict:
    payload = {
        "title": "速干杯带货",
        "content_mode": "ad",
        "generation_mode": "storyboard",
        "style": "Realistic",
        "target_duration": 60,
        "episodes": [{"episode": 1, "title": "", "script_file": "scripts/episode_1.json"}],
        "characters": {"主播": {"description": "出镜模特"}},
        "scenes": {"客厅": {"description": "现代客厅"}},
        "props": {"速干杯": {"description": "主推商品"}},
    }
    payload.update(overrides)
    return payload


def _validate_project(tmp_path, payload: dict):
    _write_json(tmp_path / "projects" / "demo" / "project.json", payload)
    return DataValidator(projects_dir=str(tmp_path / "projects")).validate_project("demo")


class TestAdProjectValidation:
    """广告/短片项目的 project.json 校验：target_duration 字段与恒单集约束。"""

    def test_ad_episodes_must_be_single_episode_one(self, tmp_path):
        multi = _ad_project_payload(
            episodes=[
                {"episode": 1, "title": "", "script_file": "scripts/episode_1.json"},
                {"episode": 2, "title": "", "script_file": "scripts/episode_2.json"},
            ]
        )
        result = _validate_project(tmp_path, multi)
        assert not result.valid
        assert any("episodes" in e for e in result.errors)

        wrong_num = _ad_project_payload(episodes=[{"episode": 2, "title": "", "script_file": "scripts/episode_2.json"}])
        result = _validate_project(tmp_path, wrong_num)
        assert not result.valid

        empty = _ad_project_payload(episodes=[])
        result = _validate_project(tmp_path, empty)
        assert not result.valid

    def test_target_duration_rejected_outside_ad(self, tmp_path):
        payload = _project_payload("narration")
        payload["target_duration"] = 60
        result = _validate_project(tmp_path, payload)
        assert not result.valid
        assert any("target_duration" in e for e in result.errors)


class TestGenerationModeValidation:
    """生成模式（generation_mode）必填二值与宫格开关（grid_storyboard）类型校验。"""

    @pytest.mark.parametrize("mode", [{"value": "storyboard"}, ["storyboard"], 5])
    def test_non_scalar_route_reported_as_error(self, tmp_path, mode):
        """非标量脏值报校验错误而非抛异常——归档导入据此返回 400 而不是 500。"""
        payload = _project_payload()
        payload["generation_mode"] = mode
        result = _validate_project(tmp_path, payload)
        assert not result.valid
        assert any("generation_mode 值无效" in e for e in result.errors)


class TestAdEpisodeValidation:
    """广告/短片剧本（平铺 shots[]）的结构与引用完整性校验。"""

    def _ad_shot(self, **overrides) -> dict:
        shot = {
            "shot_id": "E1S01",
            "section": "hook",
            "duration_seconds": 3,
            "voiceover_text": "三秒速干，告别水渍",
            "characters_in_shot": ["主播"],
            "scenes": ["客厅"],
            "props": [],
            "products_in_shot": [],
            "image_prompt": "img",
            "video_prompt": "vid",
        }
        shot.update(overrides)
        return shot

    def _validate(self, tmp_path, shots: list[dict], project: dict | None = None):
        project_dir = tmp_path / "projects" / "demo"
        _write_json(project_dir / "project.json", project or _ad_project_payload())
        _write_json(
            project_dir / "scripts" / "episode_1.json",
            {"episode": 1, "title": "速干杯带货", "content_mode": "ad", "shots": shots},
        )
        return DataValidator(projects_dir=str(tmp_path / "projects")).validate_episode("demo", "episode_1.json")

    def test_shot_reference_accepts_nfc_nfd_mismatch_on_storyboard_path(self, tmp_path):
        """storyboard 路径的资产引用同样按 NFC 归一比对：该路径的参考图装配
        （lib.artifacts.generation_input，经引用目录解析）归一后索引，校验层
        若在此原样比对会拒掉装配其实能解析的合法名字。"""
        import unicodedata

        name_nfc = unicodedata.normalize("NFC", "Hiếu")
        name_nfd = unicodedata.normalize("NFD", "Hiếu")
        assert name_nfc != name_nfd

        project = _ad_project_payload(characters={name_nfd: {"description": "出镜模特"}})
        result = self._validate(tmp_path, [self._ad_shot(characters_in_shot=[name_nfc])], project=project)
        assert result.valid, result.errors


class TestAdEpisodeValidationEdgeCases:
    """ad storyboard 剧本的脏数据容错。"""

    def test_non_string_shot_id_reported_not_crash(self, tmp_path):
        project_dir = tmp_path / "projects" / "demo"
        _write_json(project_dir / "project.json", _ad_project_payload())
        _write_json(
            project_dir / "scripts" / "episode_1.json",
            {
                "episode": 1,
                "title": "T",
                "content_mode": "ad",
                "shots": [{"shot_id": 101, "voiceover_text": "x", "image_prompt": "i", "video_prompt": "v"}],
            },
        )
        result = DataValidator(projects_dir=str(tmp_path / "projects")).validate_episode("demo", "episode_1.json")
        assert not result.valid
        assert any("shot_id" in e for e in result.errors)

    def test_products_bucket_not_dict_reported_not_crash(self, tmp_path):
        project = _ad_project_payload()
        project["products"] = ["速干杯"]
        project_dir = tmp_path / "projects" / "demo"
        _write_json(project_dir / "project.json", project)
        _write_json(
            project_dir / "scripts" / "episode_1.json",
            {
                "episode": 1,
                "title": "T",
                "content_mode": "ad",
                "shots": [
                    {
                        "shot_id": "E1S01",
                        "voiceover_text": "x",
                        "products_in_shot": ["速干杯"],
                        "image_prompt": "i",
                        "video_prompt": "v",
                    }
                ],
            },
        )
        result = DataValidator(projects_dir=str(tmp_path / "projects")).validate_episode("demo", "episode_1.json")
        assert not result.valid
        assert any("products_in_shot" in e for e in result.errors)


class TestAdReferenceVideoUnitsValidation:
    """ad 参考生视频与其他创作类型共用自包含 video_units 校验。"""

    @staticmethod
    def _unit(**overrides) -> dict:
        unit = {
            "unit_id": "E1U1",
            "text": "@[主播] 展示 @[速干杯]",
            "duration_seconds": 7,
            "generated_assets": {"status": "pending"},
        }
        unit.update(overrides)
        return unit

    def _validate(self, tmp_path, units) -> object:
        project_dir = tmp_path / "projects" / "demo"
        project = _ad_project_payload(
            generation_mode="reference_video",
            products={"速干杯": {"description": "主推商品"}},
        )
        _write_json(project_dir / "project.json", project)
        _write_json(
            project_dir / "scripts" / "episode_1.json",
            {"episode": 1, "title": "速干杯带货", "content_mode": "ad", "video_units": units},
        )
        return DataValidator(projects_dir=str(tmp_path / "projects")).validate_episode("demo", "episode_1.json")

    def test_normal_unit_rejects_empty_text_and_zero_duration(self, tmp_path):
        result = self._validate(tmp_path, [self._unit(text="   ", duration_seconds=0, needs_replan=False)])
        assert not result.valid
        assert any("text" in error for error in result.errors)
        assert any("duration_seconds" in error for error in result.errors)


def _episode_for_kind(kind: str, items: object) -> tuple[dict, dict]:
    """按骨架种类构造 (project, episode)：episode 的骨架数组键置为传入的 items（可为非法值）。"""
    content_mode, gen_mode = {
        "segments": ("narration", None),
        "scenes": ("drama", None),
        "shots": ("ad", None),
        "video_units": ("narration", "reference_video"),
    }[kind]
    project = _ad_project_payload() if content_mode == "ad" else _project_payload(content_mode)
    episode: dict = {"episode": 1, "title": "第一集", "content_mode": content_mode, kind: items}
    if gen_mode:
        project["generation_mode"] = gen_mode
        episode["generation_mode"] = gen_mode
    return project, episode


@pytest.mark.parametrize("kind", ["segments", "scenes", "shots", "video_units"])
class TestSkeletonEntryTypeGuards:
    """四种骨架的校验循环遇非 dict 条目 / 骨架字段非 list：记错误、valid=False、不抛异常。"""

    def _validate(self, tmp_path, project: dict, episode: dict):
        project_dir = tmp_path / "projects" / "demo"
        _write_json(project_dir / "project.json", project)
        _write_json(project_dir / "scripts" / "episode_1.json", episode)
        return DataValidator(projects_dir=str(tmp_path / "projects")).validate_episode("demo", "episode_1.json")

    def test_non_dict_entry_reported_not_crash(self, tmp_path, kind):
        project, episode = _episode_for_kind(kind, ["不是对象", {}])
        result = self._validate(tmp_path, project, episode)
        assert not result.valid
        assert any(f"{kind}[0]" in error for error in result.errors), result.errors

    def test_non_list_skeleton_field_reported_not_crash(self, tmp_path, kind):
        project, episode = _episode_for_kind(kind, {"E1S01": {}})
        result = self._validate(tmp_path, project, episode)
        assert not result.valid
        assert any(kind in error and "数组" in error for error in result.errors), result.errors


class TestInvalidContentModeEpisodeValidation:
    """content_mode 存在但非法（遗留/脏数据）：resolve_declared_kind 对此 fail-loud 抛 ValueError，
    但剧集级校验的契约是把脏数据报告成结构化错误，不让异常向外传播。"""

    def test_validate_episode_reports_structured_error_not_crash(self, tmp_path):
        project_dir = tmp_path / "projects" / "demo"
        _write_json(project_dir / "project.json", _project_payload("bogus_legacy"))
        _write_json(
            project_dir / "scripts" / "episode_1.json",
            {"episode": 1, "title": "第一集", "segments": []},
        )

        result = DataValidator(projects_dir=str(tmp_path / "projects")).validate_episode("demo", "episode_1.json")

        assert not result.valid
        assert any("content_mode" in error for error in result.errors), result.errors

    def test_validate_project_tree_reports_structured_error_not_crash(self, tmp_path):
        payload = _project_payload("bogus_legacy")
        payload["episodes"] = [{"episode": 1, "title": "x", "script_file": "scripts/episode_1.json"}]
        project_dir = tmp_path / "projects" / "demo"
        _write_json(project_dir / "project.json", payload)
        _write_json(
            project_dir / "scripts" / "episode_1.json",
            {"episode": 1, "title": "第一集", "segments": []},
        )

        result = DataValidator(projects_dir=str(tmp_path / "projects")).validate_project_tree(project_dir)

        assert not result.valid
        assert any("content_mode" in error for error in result.errors), result.errors


class TestCharacterDerivativesStructure:
    """衍生表的结构校验：两个字段都被下游当文本消费，非字符串须在落盘前拒绝。"""

    def test_non_object_table_reaches_the_asset_definition_subset(self):
        """衍生表的结构错误须带 ``val_asset_`` 前缀，否则资产子集校验会把脏形状判为合法。"""
        project = _project_payload()
        project["characters"]["姜月茴"]["derivatives"] = "dirty"
        result = DataValidator("/tmp").validate_asset_definitions(project)
        assert not result.valid
        assert [message.key for message in result.error_messages] == ["val_asset_field_must_be_object"]

    def test_derivative_error_names_the_reference_form(self):
        project = _project_payload()
        project["characters"]["姜月茴"]["derivatives"] = {"战斗装": {"description": 3}}
        errors = DataValidator("/tmp").validate_project_payload(project).errors
        assert "姜月茴/战斗装" in errors[0]


class TestAssetDescription:
    """资产描述只是生成资产图的输入：存在时须为字符串，空串与缺省都合法。"""

    _BUCKETS = ("characters", "scenes", "props", "products")

    @staticmethod
    def _payload_with(bucket: str, entry: dict) -> dict:
        project = _project_payload()
        project["products"] = {"保温杯": {"description": "不锈钢保温杯"}}
        project[bucket] = {"无描述资产": entry}
        return project

    @pytest.mark.parametrize("bucket", _BUCKETS)
    @pytest.mark.parametrize("description", [None, 3, {"text": "x"}, ["x"]])
    def test_non_string_description_rejected(self, bucket, description):
        project = self._payload_with(bucket, {"description": description})

        result = DataValidator("/tmp").validate_asset_definitions(project)

        assert not result.valid
        assert [message.key for message in result.error_messages] == ["val_asset_field_must_be_string"]
        assert "无描述资产" in result.errors[0]
        assert "description" in result.errors[0]


class TestPendingPromptValidation:
    def test_pending_prompts_are_not_reported_as_missing(self, tmp_path):
        """机械转换落盘的条目 image_prompt / video_prompt 为 None：属于待生成态，校验不报错。"""
        project_dir = tmp_path / "projects" / "demo"
        _write_json(project_dir / "project.json", _project_payload())
        _write_json(
            project_dir / "scripts" / "episode_1.json",
            {
                "episode": 1,
                "title": "第一集",
                "content_mode": "narration",
                "segments": [
                    {
                        "segment_id": "E1S01",
                        "duration_seconds": 5,
                        "novel_text": "他推开门。",
                        "characters_in_segment": [],
                        "scenes": [],
                        "props": [],
                        "image_prompt": None,
                        "video_prompt": None,
                    }
                ],
            },
        )

        result = DataValidator(projects_dir=str(tmp_path / "projects")).validate_episode("demo", "episode_1.json")

        assert not any("image_prompt" in error or "video_prompt" in error for error in result.errors)


@pytest.mark.parametrize("field", ["characters", "scenes", "props", "products"])
@pytest.mark.parametrize("invalid", [[], "", False, 0, None, "bad"])
def test_asset_catalog_must_be_an_object(field, invalid):
    result = DataValidator("/tmp").validate_project_payload({**_project_payload(), field: invalid})
    assert any(
        message.key == "val_field_must_be_object" and message.params["field"] == field
        for message in result.error_messages
    )


@pytest.mark.parametrize(
    ("file", "key"),
    [("project.json", "val_cannot_load_project_json"), ("scripts/episode_1.json", "val_cannot_load_script")],
)
def test_non_object_project_or_script_reports_load_error(tmp_path, file, key):
    project = _project_payload()
    project["episodes"] = [{"episode": 1, "title": "T", "script_file": "scripts/episode_1.json"}]
    _write_json(tmp_path / "project.json", project)
    (tmp_path / "scripts").mkdir()
    (tmp_path / file).write_text("[]", encoding="utf-8")

    validator = DataValidator(projects_dir=str(tmp_path))
    for result in (
        validator.validate_project_tree(tmp_path),
        validator.validate_episode_file(tmp_path, "episode_1.json"),
    ):
        assert key in [message.key for message in result.error_messages]


@pytest.mark.parametrize(("kind", "field"), [("segments", "segment_id"), ("scenes", "scene_id")])
def test_non_string_id_reports_format_error(tmp_path, kind, field):
    project, episode = _episode_for_kind(kind, [{field: 1}])
    result = DataValidator(projects_dir=str(tmp_path)).validate_episode_payload(tmp_path, project, episode)
    assert "val_id_format" in [message.key for message in result.error_messages]


def test_boolean_episode_number_is_not_episode_one(tmp_path):
    project, episode = _episode_for_kind("segments", [])
    episode["episode"] = True
    result = DataValidator(projects_dir=str(tmp_path)).validate_episode_payload(tmp_path, project, episode)
    assert "val_episode_missing_num" in [message.key for message in result.error_messages]


@pytest.mark.parametrize(("voiceover", "valid"), [("   ", True), ("有旁白", False)])
def test_zero_duration_requires_empty_replan_shell(tmp_path, voiceover, valid):
    unit = {"unit_id": "E1U1", "needs_replan": True, "duration_seconds": 0, "text": "", "voiceover": voiceover}
    project, episode = _episode_for_kind("video_units", [unit])
    result = DataValidator(projects_dir=str(tmp_path)).validate_episode_payload(tmp_path, project, episode)
    assert result.valid is valid
    assert ("val_duration_invalid" in [message.key for message in result.error_messages]) is not valid
