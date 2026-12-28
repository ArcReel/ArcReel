from lib.project.project_migrations.v22_prompts import convert_item
from lib.script.reference_video.text_parser import extract_mentions
from lib.speech.speech_composition import SpeechMode, SpeechProblemCode, admit_script_unit


def test_convert_item_upgrades_drama_scene_dialogue_and_voiceover_list():
    dialogue_only = {
        "scene_id": "E1S01",
        "image_prompt": {
            "scene": " @[林晓] 站在站台 ",
            "composition": {"shot_type": "Close-up", "lighting": "Warm", "ambiance": "Calm"},
        },
        "video_prompt": {
            "action": " 挥手 ",
            "camera_motion": "Pan Left",
            "ambiance_audio": "Wind",
            "dialogue": [{"speaker": "林晓", "line": "等我 & 别走"}],
        },
    }
    assert convert_item(dialogue_only, "scenes") is False
    assert "utterances" not in dialogue_only
    assert dialogue_only["video_prompt"] == (
        'Action: 挥手\nCamera_Motion: Pan Left\nAmbiance_Audio: Wind\n<say who="林晓">等我 &amp; 别走</say>'
    )
    assert admit_script_unit("scenes", dialogue_only).mode is SpeechMode.CHARACTER_SPEECH

    mixed_scene = {
        "scene_id": "E1S02",
        "voiceover": ["清晨薄雾", "末班车远去"],
        "video_prompt": {
            "action": "转身",
            "dialogue": [{"speaker": "林晓", "line": "再见"}],
        },
    }
    assert convert_item(mixed_scene, "scenes") is True
    assert mixed_scene["needs_replan"] is True
    assert mixed_scene["voiceover"] == "清晨薄雾\n末班车远去"
    assert '<say who="林晓">再见</say>' in mixed_scene["video_prompt"]
    assert [p.code for p in admit_script_unit("scenes", mixed_scene, ignore_marker=True).problems] == [
        SpeechProblemCode.MIXED_SPEECH
    ]


def test_convert_item_upgrades_narration_segments_and_ad_shots():
    segment = {
        "segment_id": "E1S01",
        "novel_text": "风吹过旷野。",
        "video_prompt": {
            "action": "荒野长风",
            "dialogue": [{"speaker": "旁白", "line": "风吹过旷野。"}],
        },
    }
    assert convert_item(segment, "segments") is False
    assert "utterances" not in segment
    assert "<say" not in segment["video_prompt"]
    assert admit_script_unit("segments", segment).mode is SpeechMode.NARRATOR_VOICEOVER

    mixed_shot = {
        "shot_id": "E1S01",
        "section": "hook",
        "voiceover_text": "三秒速干",
        "image_prompt": "杯子特写",
        "video_prompt": "翻转杯身",
        "utterances": [{"kind": "dialogue", "speaker": "主播", "text": "看这里"}],
    }
    assert convert_item(mixed_shot, "shots") is True
    assert mixed_shot["needs_replan"] is True
    assert "utterances" not in mixed_shot
    assert mixed_shot["video_prompt"] == '翻转杯身\n<say who="主播">看这里</say>'


def test_convert_item_upgrades_reference_video_units_dialogue_and_voiceover_braces():
    dialogue_unit = {
        "unit_id": "E1U1",
        "text": "@[酒馆] 内景。\n@[张三/劲装]：{今晚我请。}\n@[张三/劲装] 坐下，@[李四]：{多谢。}",
    }
    assert convert_item(dialogue_unit, "video_units") is False
    assert dialogue_unit["text"] == (
        '@[酒馆] 内景。\n<say who="张三">今晚我请。</say>\n@[张三/劲装] 坐下， <say who="李四">多谢。</say>'
    )
    assert extract_mentions(dialogue_unit["text"]) == ["酒馆", "张三/劲装"]
    assert "voiceover" not in dialogue_unit
    assert admit_script_unit("video_units", dialogue_unit).mode is SpeechMode.CHARACTER_SPEECH

    vo_unit = {
        "unit_id": "E1U2",
        "text": "@[酒馆] 外景，旁白：{那年冬天格外冷。}\n夜色降临，解说：{列车开了。}\n{雪落了一整夜。}",
    }
    assert convert_item(vo_unit, "video_units") is False
    assert vo_unit["text"] == "@[酒馆] 外景，\n夜色降临，解说："
    assert vo_unit["voiceover"] == "那年冬天格外冷。\n列车开了。\n雪落了一整夜。"
    assert admit_script_unit("video_units", vo_unit).mode is SpeechMode.NARRATOR_VOICEOVER

    mixed_unit = {
        "unit_id": "E1U3",
        "text": "@[张三]：{快走！}\n画外音：{风暴将至。}",
    }
    assert convert_item(mixed_unit, "video_units") is True
    assert mixed_unit["needs_replan"] is True
    assert mixed_unit["text"] == '<say who="张三">快走！</say>'
    assert mixed_unit["voiceover"] == "风暴将至。"

    bad_speaker_scene = {
        "scene_id": "E1S03",
        "video_prompt": "推近",
        "utterances": [{"kind": "dialogue", "speaker": "/劲装", "text": "无本体角色"}],
    }
    assert convert_item(bad_speaker_scene, "scenes") is True
    assert "<say" not in bad_speaker_scene["video_prompt"]
    assert admit_script_unit("scenes", bad_speaker_scene).allowed is True
