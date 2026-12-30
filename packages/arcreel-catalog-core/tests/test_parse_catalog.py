"""实例侧从宽：不认识的内容不阻断读入，只有结构无法解析时整份拒收。"""

import pytest
from catalog_factories import catalog, text_entry

from arcreel_catalog_core import (
    CatalogFormatError,
    DurationConstraints,
    ImageFacts,
    TextFacts,
    VideoFacts,
    check_entry,
    dump_entry,
    parse_catalog,
    parse_entry,
)


def test_optional_media_inputs_round_trip_without_changing_legacy_text_facts():
    raw = text_entry()
    legacy = parse_entry(raw)
    assert dump_entry(legacy)["facts"] == raw["facts"]
    assert isinstance(legacy.facts, TextFacts)
    assert not legacy.facts.audio_input
    assert not legacy.facts.video_input
    raw["facts"].update(audio_input=True, video_input=True)
    assert not check_entry(raw)
    entry = parse_entry(raw)
    assert entry.facts == TextFacts(
        image_input=True, structured_output=True, max_output_tokens=65536, audio_input=True, video_input=True
    )
    assert dump_entry(entry)["facts"] == raw["facts"]


def test_unknown_fields_are_ignored():
    data = catalog()
    data["published_by"] = "bot"
    data["entries"][0]["benchmark"] = 91.2
    data["entries"][0]["price"]["meters"][0]["note"] = "long context"
    data["builtin_providers"]["kling"]["models"][0]["region"] = "cn"

    parsed = parse_catalog(data)

    assert [entry.key.ref for entry in parsed.entries] == [
        "google/gemini-3.1-pro",
        "kuaishou/kling-v3-omni",
        "kuaishou/kling-v3-omni",
        "alibaba/qwen3-tts-flash",
    ]
    assert parsed.entries[1].facts == VideoFacts(
        durations=(5, 10),
        resolutions=("720p", "1080p"),
        duration_constraints=DurationConstraints(by_resolution={"1080p": (5,)}, with_reference_images=(5,)),
    )
    assert parsed.entries[2].facts == ImageFacts(text_to_image=True, image_to_image=True, resolutions=("1K", "2K"))


@pytest.mark.parametrize(
    ("entry_index", "path", "value", "unrecognized"),
    [
        pytest.param(0, ("meters", 2, "meter"), "reasoning_tokens", ("reasoning_tokens",), id="计量项"),
        pytest.param(1, ("meters", 0, "dims"), ["resolution", "audio", "fps"], ("fps",), id="选择维度"),
        pytest.param(0, ("currency",), "EUR", ("EUR",), id="币种"),
    ],
)
def test_price_table_depending_on_unknown_vocabulary_is_unpriceable(
    entry_index: int, path: tuple[str | int, ...], value: object, unrecognized: tuple[str, ...]
):
    data = catalog()
    node = data["entries"][entry_index]["price"]
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value

    price = parse_catalog(data).entries[entry_index].price

    assert price is not None
    assert price.unrecognized_keys == unrecognized
    assert not price.is_priceable


def test_known_price_table_is_priceable():
    price = parse_catalog(catalog()).entries[0].price

    assert price is not None
    assert price.is_priceable


def test_entry_of_unknown_media_type_is_skipped():
    data = catalog()
    data["entries"][3]["media_type"] = "music"

    parsed = parse_catalog(data)

    assert [entry.media_type for entry in parsed.entries] == ["text", "video", "image"]


def test_amphibious_listing_resolves_to_entry_of_its_media_type():
    parsed = parse_catalog(catalog())
    image_model = parsed.builtin_providers["kling"].models[1]

    entry = parsed.entry_of(image_model)

    assert entry is not None
    assert (entry.key.ref, entry.media_type, entry.display_name) == (
        "kuaishou/kling-v3-omni",
        "image",
        "可灵 V3 Omni（图片）",
    )


def test_endpoint_declaration_is_optional_and_unknown_names_are_kept():
    """实例侧不按端点清单拒收：较新的数据可能挂接这个版本还不认识的端点。"""
    data = catalog()
    data["builtin_providers"]["gemini-aistudio"]["models"][0].pop("endpoint")
    data["builtin_providers"]["kling"]["models"][0]["endpoint"] = "kling-video-v9"

    providers = parse_catalog(data).builtin_providers

    assert [model.endpoint for model in providers["kling"].models] == ["kling-video-v9", "kling-image"]
    assert providers["gemini-aistudio"].models[0].endpoint is None


def test_provider_model_resolutions_rejects_non_list():
    data = catalog()
    data["builtin_providers"]["kling"]["models"][0]["resolutions"] = "720p"

    with pytest.raises(CatalogFormatError):
        parse_catalog(data)


def test_agent_protocols_are_read_and_preserve_future_values():
    data = catalog()
    data["builtin_providers"]["gemini-aistudio"]["models"][0].update(
        agent_protocols=["gemini", "future_proto"],
        default_agent_protocol="gemini",
    )
    parsed = parse_catalog(data)
    model = parsed.builtin_providers["gemini-aistudio"].models[0]
    assert model.agent_protocols == ("gemini", "future_proto")
    assert model.default_agent_protocol == "gemini"
