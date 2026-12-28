from typing import Any


def narration_script(**overrides: Any) -> dict[str, Any]:
    segment = {
        "segment_id": "E1S01",
        "duration_seconds": 4,
        "novel_text": "原文",
        "characters_in_segment": ["角色A"],
        "scenes": ["场景A"],
        "props": ["道具A"],
        "image_prompt": "场景描述",
        "video_prompt": "转身",
    }
    script = {
        "episode": 1,
        "title": "标题",
        "content_mode": "narration",
        "summary": "摘要",
        "novel": {"title": "小说", "chapter": "第一章"},
        "segments": [segment],
    }
    script.update(overrides)
    return script


def drama_script() -> dict[str, Any]:
    scene = {
        "scene_id": "E1S01",
        "duration_seconds": 8,
        "characters_in_scene": ["角色A"],
        "scenes": ["场景A"],
        "props": [],
        "image_prompt": "场景描述",
        "video_prompt": '转身 <say who="角色A">台词</say>',
        "voiceover": "",
    }
    return {
        "episode": 1,
        "title": "标题",
        "content_mode": "drama",
        "summary": "摘要",
        "novel": {"title": "小说", "chapter": "第一章"},
        "scenes": [scene],
    }


def ad_script() -> dict[str, Any]:
    shot = {
        "shot_id": "E1S01",
        "section": "hook",
        "duration_seconds": 5,
        "voiceover_text": "口播文案",
        "characters_in_shot": ["角色A"],
        "scenes": [],
        "props": [],
        "products_in_shot": ["商品A"],
        "image_prompt": "场景描述",
        "video_prompt": "转身",
    }
    return {"episode": 1, "title": "标题", "content_mode": "ad", "shots": [shot]}


def make_reference_script(episode: int = 1) -> dict[str, Any]:
    return {
        "episode": episode,
        "title": "标题",
        "content_mode": "narration",
        "summary": "摘要",
        "novel": {"title": "小说", "chapter": "第一章"},
        "video_units": [
            {
                "unit_id": "E1U1",
                "text": "@[角色A] 走进 @[场景A]",
                "duration_seconds": 8,
            }
        ],
    }
