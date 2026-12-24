"""``apply_reference_audio`` 对精确匹配单口可选音频消费节点的兼容测试。"""

from dataclasses import replace

import pytest

from lib.custom_provider.comfyui import audio_inputs as audio_inputs_mod
from lib.custom_provider.comfyui.inference_rules import (
    ConsumerPort,
    InputName,
    OptionalInput,
    load_inference_rules,
)


def _patch_exact_audio_consumer(monkeypatch: pytest.MonkeyPatch) -> None:
    base = load_inference_rules("video")
    exact_port = ConsumerPort(input=InputName("audio", prefix=False), class_types=frozenset({"CustomAudioConsumer"}))
    exact_optional = OptionalInput(class_type="CustomAudioConsumer", input=InputName("audio", prefix=False))
    consumer_ports = dict(base.consumer_ports)
    consumer_ports["reference_audio"] = (*consumer_ports.get("reference_audio", ()), exact_port)
    patched = replace(
        base,
        consumer_ports=consumer_ports,
        optional_inputs=(*base.optional_inputs, exact_optional),
    )
    monkeypatch.setattr(audio_inputs_mod, "load_inference_rules", lambda media_type: patched)


def _workflow_and_bindings() -> tuple[dict, dict]:
    workflow = {
        "1": {"class_type": "LoadAudio", "inputs": {"audio": "placeholder.wav"}},
        "2": {"class_type": "CustomAudioConsumer", "inputs": {"audio": ["1", 0]}},
        "3": {"class_type": "SaveVideo", "inputs": {"video": ["2", 0]}},
    }
    bindings = {
        "output": [{"node": "3", "class_type": "SaveVideo"}],
        "reference_audio": [{"node": "1", "input": "audio", "class_type": "LoadAudio"}],
    }
    return workflow, bindings


def test_apply_reference_audio_accepts_exact_non_indexed_port(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_exact_audio_consumer(monkeypatch)
    workflow, bindings = _workflow_and_bindings()

    dropped = audio_inputs_mod.apply_reference_audio(workflow, bindings, ["uploaded/voice.wav"])

    assert dropped == ()
    assert workflow["1"]["inputs"]["audio"] == "uploaded/voice.wav"
    assert workflow["2"]["inputs"]["audio"] == ["1", 0]


def test_apply_reference_audio_drops_unused_exact_optional_consumer(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_exact_audio_consumer(monkeypatch)
    workflow, bindings = _workflow_and_bindings()

    dropped = audio_inputs_mod.apply_reference_audio(workflow, bindings, [])

    assert dropped == ("1",)
    assert "1" not in workflow
    assert "audio" not in workflow["2"]["inputs"]
