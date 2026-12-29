"""节点绑定推断：候选、分数、信号与提示。

样本 workflow 取自 ComfyUI 官方模板库与 Kijai 的社区示例所抽样出的节点形态，按「Export (API)」
格式写成——官方模板库存的是画布存档，不能直接当 API 格式用。
"""

import json
from pathlib import Path

import pytest

from arcreel_market_core.comfyui.bindings import BINDING_KEYS_BY_MEDIA_TYPE
from lib.custom_provider.comfyui.inference import (
    BindingSignal,
    BindingState,
    InferenceNote,
    infer_bindings,
)

DATA = Path(__file__).parent / "data"

SAMPLES = {
    "wan21_t2v": "video",
    "wan22_moe_t2v": "video",
    "ltxv_i2v": "video",
    "two_stage_sdxl_svd": "video",
    "kijai_wanvideo_flf2v": "video",
    "wan_vace_flf2v": "video",
    "minimax_h3_ref2v": "video",
    "minimax_h3_i2v": "video",
    "flux_kontext_edit": "image",
    "qwen_image_edit_2509": "image",
    "sdxl_batch_t2i": "image",
}

GRADED_SIGNALS = (
    BindingSignal.MANUAL_BINDING,
    BindingSignal.TITLE_MARKER,
    BindingSignal.EXTERNAL_NODE_FAMILY,
    BindingSignal.SAMPLER_PORT_TRACE,
    BindingSignal.ALIAS_WITH_CLASS_TYPE,
    BindingSignal.ALIAS_ONLY,
    BindingSignal.LINK_TRACE,
)


def sample_workflow(name: str) -> dict:
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


def infer_sample(name: str, *, bindings: dict | None = None, workflow: dict | None = None):
    return infer_bindings(
        {
            "media_type": SAMPLES[name],
            "workflow": workflow if workflow is not None else sample_workflow(name),
            "bindings": bindings if bindings is not None else {},
        }
    )


def landings(result, key: str) -> list[tuple[str, str | None]]:
    return [(c.node, c.input) for c in result.keys[key].candidates if c.selected]


def offered(result, key: str) -> list[tuple[str, str | None]]:
    return [(c.node, c.input) for c in result.keys[key].candidates]


def signals_on(result, key: str) -> set[str]:
    return {hit.signal.value for c in result.keys[key].candidates for hit in c.signals}


def graded_on(result, key: str) -> set[str]:
    return signals_on(result, key) & {signal.value for signal in GRADED_SIGNALS}


def note_codes(result, key: str) -> set[str]:
    return {note.code.value for note in result.keys[key].notes}


def marked(workflow: dict, node: str, title: str) -> dict:
    workflow[node]["_meta"] = {"title": title}
    return workflow


@pytest.mark.parametrize("name", sorted(SAMPLES))
def test_every_sample_gets_a_verdict_on_every_semantic_key(name):
    result = infer_sample(name)
    assert set(result.keys) == BINDING_KEYS_BY_MEDIA_TYPE[SAMPLES[name]]
    for key, verdict in result.keys.items():
        assert isinstance(verdict.state, BindingState), key


def test_a_tie_at_the_top_is_ambiguous_and_selects_nothing():
    """两段式 workflow 的两个采样器各有一个种子，谁也不比谁更像答案。"""
    result = infer_sample("two_stage_sdxl_svd")
    assert result.keys["seed"].state is BindingState.AMBIGUOUS
    assert landings(result, "seed") == []
    assert offered(result, "seed") == [("3", "seed"), ("14", "seed")]
    assert result.savable is False


def test_a_title_marker_suppresses_the_other_signals_on_that_key_only():
    """标记按语义键抑制推断：正向文本改判给被标记的节点，别的键照原样推断。"""
    workflow = marked(sample_workflow("wan21_t2v"), "7", "ARCREEL:prompt 我说了算")
    result = infer_sample("wan21_t2v", workflow=workflow)
    assert landings(result, "prompt") == [("7", "text")]
    assert graded_on(result, "prompt") == {BindingSignal.TITLE_MARKER.value}
    assert landings(result, "seed") == landings(infer_sample("wan21_t2v"), "seed")


def test_autogrow_reference_slots_record_the_entry_they_feed():
    """海螺 H3 的参考图是可增生的 ``ref_images.ref_image_N``，逐槽记下它接到哪个口。

    ``consumer`` 只由推断得出、不随绑定保存下来，故这条断言守的是「重导入一份已用过的 workflow
    时仍推得出它」：推不出来，张数少于槽位时就只能重复填充最后一张。
    """
    result = infer_sample("minimax_h3_ref2v")
    targets = [c.target for c in result.keys["reference_images"].candidates if c.selected]
    assert [t["node"] for t in targets] == [str(node) for node in range(401, 410)]
    assert [t["consumer"]["input"] for t in targets] == [f"ref_images.ref_image_{slot}" for slot in range(9)]


def test_minimax_h3_first_and_last_frames_are_told_apart_by_their_named_ports():
    """海螺 H3 图生视频的首尾帧入口叫 ``first_frame`` / ``last_frame``，读图节点不带标题标记也认得出。

    首尾帧条目不记 ``consumer``，接到哪个口只体现在连线追溯信号上；这两张图也不会被当成参考图。
    """
    result = infer_sample("minimax_h3_i2v")
    for key, node, port in (("start_image", "401", "first_frame"), ("end_image", "402", "last_frame")):
        selected = [c for c in result.keys[key].candidates if c.selected]
        assert [(c.node, c.input) for c in selected] == [(node, "image")], key
        traced = [dict(hit.params) for c in selected for hit in c.signals if hit.signal is BindingSignal.LINK_TRACE]
        assert traced == [{"consumer": "136", "input": port}], key
    assert offered(result, "reference_images") == []


def test_a_field_two_keys_want_equally_is_left_to_neither():
    """同一张读图既接首帧入口又接参考图入口：两个键分数并列，谁都不自动拿。"""
    workflow = sample_workflow("wan21_t2v")
    workflow["20"] = {"class_type": "LoadImage", "inputs": {"image": "a.png"}, "_meta": {"title": "图"}}
    workflow["21"] = {"class_type": "WanImageToVideo", "inputs": {"positive": ["6", 0], "start_image": ["20", 0]}}
    workflow["22"] = {"class_type": "WanVaceToVideo", "inputs": {"positive": ["6", 0], "reference_image": ["20", 0]}}

    result = infer_sample("wan21_t2v", workflow=workflow)

    assert result.keys["start_image"].state is BindingState.NOT_FOUND
    assert result.keys["reference_images"].state is BindingState.NOT_FOUND


def test_a_saved_binding_keeps_its_field_and_inference_yields_it_instead():
    """用户确认过的落点不由推断让出：已保存绑定的权重高于任何推断信号，标记也压不过它。"""
    marker = "ARCREEL:prompt"
    workflow = marked(sample_workflow("wan21_t2v"), "7", marker)
    saved = {"negative_prompt": [{"node": "7", "input": "text", "class_type": "CLIPTextEncode", "title": marker}]}

    result = infer_sample("wan21_t2v", workflow=workflow, bindings=saved)

    assert landings(result, "negative_prompt") == [("7", "text")]
    assert result.keys["prompt"].state is BindingState.NOT_FOUND


def test_two_saved_bindings_on_one_field_are_not_savable():
    """两边都是用户确认过的落点时推断不动它们，但这份定义不自洽，落盘前要拦下。"""
    entry = {"node": "6", "input": "text", "class_type": "CLIPTextEncode", "title": "正向"}

    assert infer_sample("wan21_t2v", bindings={"prompt": [entry], "negative_prompt": [entry]}).savable is False


def test_a_key_that_yields_a_field_does_not_settle_on_another_one_already_taken():
    """让出后改选的次选可能又撞上别人：一轮解不完，要一直解到没人再让。

    尾帧靠标记拿下 78 的读图，首帧让出它、改选 90；而参考图也认领着 90。只收集一次认领时这第二次
    撞车没人处理，首帧与参考图一起落在 90 上出去——正是落点互斥要挡的那一幕。
    """
    workflow = marked(sample_workflow("ltxv_i2v"), "78", "ARCREEL:end_image")
    workflow["90"] = {"class_type": "LoadImage", "inputs": {"image": "b.png"}, "_meta": {"title": "Load Image"}}
    workflow["91"] = {"class_type": "WanVaceToVideo", "inputs": {"reference_image": ["90", 0]}}
    workflow["92"] = {"class_type": "WanImageToVideo", "inputs": {"start_image": ["90", 0]}}

    result = infer_sample("ltxv_i2v", workflow=workflow)

    assert landings(result, "end_image") == [("78", "image")]
    assert landings(result, "start_image") == []
    assert landings(result, "reference_images") == []
    assert note_codes(result, "reference_images") == {InferenceNote.TARGET_TAKEN.value}
    assert result.savable is True


def test_a_result_is_savable_only_when_nothing_is_pending_and_the_two_required_keys_landed():
    assert infer_sample("wan21_t2v").savable is True
    assert infer_sample("kijai_wanvideo_flf2v").savable is False
    assert infer_sample("two_stage_sdxl_svd").savable is False


@pytest.mark.parametrize(
    ("node", "field", "signal"),
    [
        (
            {"class_type": "PrimitiveInt", "inputs": {"value": 5}, "_meta": {"title": "ARCREEL:duration"}},
            "value",
            BindingSignal.TITLE_MARKER,
        ),
        (
            {"class_type": "ServingInputInt", "inputs": {"argument": "duration", "value": 5}},
            "value",
            BindingSignal.EXTERNAL_NODE_FAMILY,
        ),
        ({"class_type": "Video", "inputs": {"duration": 5}}, "duration", BindingSignal.ALIAS_ONLY),
        ({"class_type": "Video", "inputs": {"duration_seconds": 5}}, "duration_seconds", BindingSignal.ALIAS_ONLY),
    ],
)
def test_duration_signal_selects_a_seconds_input(node, field, signal):
    result = infer_sample("wan21_t2v", workflow={"1": node})
    assert landings(result, "duration") == [("1", field)]
    assert graded_on(result, "duration") == {signal.value}


@pytest.mark.parametrize(
    ("saved", "marked_duration", "winner"),
    [
        ((), False, "frames"),
        ((), True, "duration"),
        (("duration",), False, "duration"),
        (("frames",), True, "frames"),
        (("duration", "frames"), False, None),
    ],
)
def test_duration_or_frames_keeps_the_stronger_choice_and_offers_the_other(saved, marked_duration, winner):
    workflow = {
        "1": {"class_type": "Video", "inputs": {"duration": 5, "length": 81}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "p"}, "_meta": {"title": "ARCREEL:prompt"}},
        "3": {"class_type": "SaveVideo", "inputs": {"images": ["1", 0]}},
    }
    if marked_duration:
        marked(workflow, "1", "ARCREEL:duration")
    fields = {"duration": "duration", "frames": "length"}
    bindings = {key: [{"node": "1", "class_type": "Video", "input": fields[key]}] for key in saved}
    result = infer_sample("wan21_t2v", workflow=workflow, bindings=bindings)
    for key, field in fields.items():
        assert offered(result, key) == [("1", field)]
        if winner is None or key == winner:
            assert landings(result, key) == [("1", field)]
        else:
            assert landings(result, key) == []
            assert result.keys[key].state is BindingState.UNBOUND
    assert result.savable is (winner is not None)


def test_saved_frames_demotes_ambiguous_duration_candidates_without_blocking_save():
    workflow = {
        "1": {"class_type": "WanImageToVideo", "inputs": {"length": 81}},
        "2": {"class_type": "AudioHelper", "inputs": {"duration": 5}},
        "3": {"class_type": "VideoHelper", "inputs": {"duration": 5}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": "p"}, "_meta": {"title": "ARCREEL:prompt"}},
        "5": {"class_type": "SaveVideo", "inputs": {"images": ["1", 0]}},
    }
    bindings = {"frames": [{"node": "1", "class_type": "WanImageToVideo", "input": "length"}]}
    result = infer_sample("wan21_t2v", workflow=workflow, bindings=bindings)
    assert landings(result, "frames") == [("1", "length")]
    assert landings(result, "duration") == []
    assert result.keys["duration"].state is BindingState.UNBOUND
    assert set(offered(result, "duration")) == {("2", "duration"), ("3", "duration")}
    assert result.savable is True
