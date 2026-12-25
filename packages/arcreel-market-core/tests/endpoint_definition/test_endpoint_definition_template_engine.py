"""声明式端点请求模板渲染。"""

import pytest

from arcreel_market_core.endpoint_definition import (
    AssetData,
    DefinitionErrorCode,
    build_context,
    effective_input_encoding,
    encode_inputs,
    render_request,
)
from arcreel_market_core.endpoint_definition.template_engine import TemplateRenderError


def _context(**parameters: object):
    return build_context({"base_url": "https://example.test", "api_key": "K/1", **parameters}, {})


def test_render_request_preserves_types_expands_each_and_guards_optional_assets():
    inputs = encode_inputs(
        {
            "first": {"source": "start_image", "encoding": "data_uri"},
            "refs": {"source": "reference_images", "encoding": "base64"},
            "tail": {"source": "end_image", "encoding": "data_uri"},
        },
        {
            "start_image": AssetData("image/png", b"first"),
            "reference_images": [AssetData("image/jpeg", b"a"), AssetData("image/webp", b"b")],
        },
    )
    context = build_context(
        {
            "base_url": "https://example.test",
            "api_key": "K/1",
            "model": "vendor/model",
            "prompt": "hello",
            "duration": 5,
            "aspect_ratio": "9:16",
            "resolution": "720p",
            "seed": None,
        },
        inputs,
    )
    request = render_request(
        {
            "method": "POST",
            "url": "{{ base_url }}/v/{{ model }}",
            "headers": {"X-Size": "{{ width }}x{{ height }}"},
            "body": {
                "prompt": "{{ prompt }}",
                "duration": "{{ duration }}",
                "seed": "{{ seed }}",
                "first": "{{ inputs.first }}",
                "refs": [
                    {"$each": {"in": "inputs.refs", "as": "ref", "item": {"data": "{{ ref }}", "n": "{{ index }}"}}}
                ],
                "last": {"$when": "tail", "data": "{{ inputs.tail }}"},
            },
        },
        context,
        enum_maps={"duration": {"5": "5s"}},
        auth={"headers": {"Authorization": "Bearer {{ api_key }}"}, "query": {"key": "{{ api_key }}"}},
    )

    assert request.url == "https://example.test/v/vendor/model?key=K%2F1"
    assert request.headers == {"X-Size": "720x1280", "Authorization": "Bearer K/1"}
    assert request.body == {
        "prompt": "hello",
        "duration": "5s",
        "first": "data:image/png;base64,Zmlyc3Q=",
        "refs": [{"data": "YQ==", "n": 0}, {"data": "Yg==", "n": 1}],
    }


def test_mixed_text_stringifies_and_missing_value_fails_loud():
    context = _context(prompt="hi", duration=5, seed=None)
    request = render_request(
        {"method": "POST", "url": "{{ base_url }}", "body": {"mix": "seed={{ prompt }}-{{ duration }}"}},
        context,
    )

    assert request.body == {"mix": "seed=hi-5"}

    with pytest.raises(TemplateRenderError) as exc_info:
        render_request(
            {"method": "POST", "url": "{{ base_url }}", "body": {"mix": "seed={{ seed }}"}},
            context,
        )
    assert exc_info.value.code is DefinitionErrorCode.TEMPLATE_TEXT_VARIABLE_NULL


def test_enum_map_miss_fails_loud():
    with pytest.raises(TemplateRenderError) as exc_info:
        render_request(
            {"method": "POST", "url": "{{ base_url }}", "body": {"d": "{{ duration }}"}},
            _context(duration=7),
            enum_maps={"duration": {"5": "5s"}},
        )
    assert exc_info.value.code is DefinitionErrorCode.ENUM_MAP_VALUE_MISSING


def test_undeclared_variable_has_a_specific_failure_code():
    with pytest.raises(TemplateRenderError) as exc_info:
        render_request(
            {"method": "POST", "url": "{{ base_url }}", "body": {"value": "{{ missing }}"}},
            _context(),
        )

    assert exc_info.value.code is DefinitionErrorCode.UNDECLARED_VARIABLE


def test_non_string_rendered_url_has_a_specific_failure_code():
    with pytest.raises(TemplateRenderError) as exc_info:
        render_request({"method": "POST", "url": "{{ port }}"}, _context(port=443))

    assert exc_info.value.code is DefinitionErrorCode.TEMPLATE_URL_NOT_STRING


def test_unknown_asset_encoding_has_a_specific_failure_code():
    with pytest.raises(TemplateRenderError) as exc_info:
        encode_inputs(
            {"first": {"source": "start_image", "encoding": "hex"}},
            {"start_image": AssetData("image/png", b"image")},
        )

    assert exc_info.value.code is DefinitionErrorCode.UNKNOWN_ASSET_ENCODING


def test_each_runtime_value_that_is_not_a_list_has_a_specific_failure_code():
    with pytest.raises(TemplateRenderError) as exc_info:
        render_request(
            {
                "method": "POST",
                "url": "{{ base_url }}",
                "body": [{"$each": {"in": "refs", "as": "ref", "item": "{{ ref }}"}}],
            },
            _context(refs=1),
        )

    assert exc_info.value.code is DefinitionErrorCode.EACH_VALUE_NOT_LIST


def test_enum_maps_apply_to_url_headers_and_auth_query_alike():
    request = render_request(
        {
            "method": "POST",
            "url": "{{ base_url }}/v?res={{ resolution }}",
            "headers": {"X-Res": "{{ resolution }}"},
            "body": {"res": "{{ resolution }}"},
        },
        _context(resolution="720p"),
        enum_maps={"resolution": {"720p": "hd"}},
        auth={"query": {"quality": "{{ resolution }}"}},
    )

    assert request.url == "https://example.test/v?res=hd&quality=hd"
    assert request.headers == {"X-Res": "hd"}
    assert request.body == {"res": "hd"}


def test_auth_query_appends_without_reencoding_existing_url_query():
    request = render_request(
        {"method": "GET", "url": "{{ base_url }}/v?model={{ model }}&note=a b"},
        _context(model="vendor/m"),
        auth={"query": {"key": "{{ api_key }}"}},
    )

    assert request.url == "https://example.test/v?model=vendor/m&note=a b&key=K%2F1"


def test_auth_query_rejects_parameter_already_present_in_url():
    with pytest.raises(TemplateRenderError) as exc_info:
        render_request(
            {"method": "GET", "url": "{{ base_url }}/v?key=static"},
            _context(),
            auth={"query": {"key": "{{ api_key }}"}},
        )
    assert exc_info.value.code is DefinitionErrorCode.AUTH_QUERY_CONFLICT


def test_auth_header_overrides_request_header_case_insensitively():
    request = render_request(
        {"method": "GET", "url": "{{ base_url }}", "headers": {"authorization": "Basic x"}},
        _context(),
        auth={"headers": {"Authorization": "Bearer {{ api_key }}"}},
    )

    assert request.headers == {"Authorization": "Bearer K/1"}


def test_object_each_spreads_key_value_pairs_into_its_parent():
    inputs = encode_inputs(
        {"refs": {"source": "reference_images", "encoding": "base64"}},
        {"reference_images": [AssetData("image/png", b"a"), AssetData("image/png", b"b")]},
    )
    request = render_request(
        {
            "method": "POST",
            "url": "https://example.test",
            "body": {
                "model": "wf",
                "$each": {"in": "inputs.refs", "as": "ref", "key": "image_{{ index }}", "value": "{{ ref }}"},
            },
        },
        build_context({}, inputs),
    )

    assert request.body == {"model": "wf", "image_0": "YQ==", "image_1": "Yg=="}


def test_empty_each_drops_its_parent_key():
    request = render_request(
        {
            "method": "POST",
            "url": "https://example.test",
            "body": {
                "images": {
                    "$each": {"in": "inputs.refs", "as": "ref", "key": "image_{{ index }}", "value": "{{ ref }}"}
                }
            },
        },
        build_context({}, {"refs": []}),
    )

    assert request.body == {}


def test_empty_array_each_drops_its_parent_key():
    request = render_request(
        {
            "method": "POST",
            "url": "https://example.test",
            "body": {"images": [{"$each": {"in": "inputs.refs", "as": "ref", "item": "{{ ref }}"}}]},
        },
        build_context({}, {"refs": []}),
    )

    assert request.body == {}


@pytest.mark.parametrize(
    ("assets", "expected"),
    [
        ({"reference_images": [AssetData("image/png", b"a")]}, {"images": ["YQ=="]}),
        ({}, {}),
    ],
)
def test_array_each_honours_sibling_when_guard(assets, expected):
    inputs = encode_inputs({"refs": {"source": "reference_images", "encoding": "base64"}}, assets)
    request = render_request(
        {
            "method": "POST",
            "url": "https://example.test",
            "body": {"images": [{"$when": "refs", "$each": {"in": "inputs.refs", "as": "ref", "item": "{{ ref }}"}}]},
        },
        build_context({}, inputs),
    )

    assert request.body == expected


def test_url_encoding_passes_prepared_urls_verbatim():
    encoded = encode_inputs(
        {
            "first": {"source": "start_image", "encoding": "url"},
            "refs": {"source": "reference_images", "encoding": "url"},
        },
        {
            "start_image": "https://cdn.example/first.png?sig=1",
            "reference_images": ["asset://provider-1", "https://cdn.example/ref2.png?sig=2"],
        },
    )

    assert encoded == {
        "first": "https://cdn.example/first.png?sig=1",
        "refs": ["asset://provider-1", "https://cdn.example/ref2.png?sig=2"],
    }


def test_url_encoding_rejects_raw_asset_bytes():
    with pytest.raises(TemplateRenderError) as caught:
        encode_inputs(
            {"first": {"source": "start_image", "encoding": "url"}},
            {"start_image": AssetData("image/png", b"png")},
        )

    assert caught.value.code is DefinitionErrorCode.INPUT_URL_REQUIRED


def test_prefer_url_overrides_data_uri_images_only_and_keeps_base64_and_audio():
    declarations = {
        "first": {"source": "start_image", "encoding": "data_uri"},
        "raw": {"source": "end_image", "encoding": "base64"},
        "audio": {"source": "reference_audio_files", "encoding": "data_uri"},
    }

    assert effective_input_encoding(declarations["first"], prefer_url=False) == "data_uri"
    assert effective_input_encoding(declarations["first"], prefer_url=True) == "url"
    assert effective_input_encoding(declarations["raw"], prefer_url=True) == "base64"
    assert effective_input_encoding(declarations["audio"], prefer_url=True) == "data_uri"

    encoded = encode_inputs(
        declarations,
        {
            "start_image": "https://cdn.example/first.png",
            "end_image": AssetData("image/png", b"end"),
            "reference_audio_files": [AssetData("audio/mpeg", b"mp3")],
        },
        prefer_url=True,
    )

    assert encoded == {
        "first": "https://cdn.example/first.png",
        "raw": "ZW5k",
        "audio": ["data:audio/mpeg;base64,bXAz"],
    }


@pytest.mark.parametrize(
    ("media_type", "resolution", "size"),
    [("image", "2K", (1440, 1440)), ("video", "720p", (720, 720))],
)
def test_width_and_height_follow_the_resolution_tiers_of_the_media_type(
    media_type: str, resolution: str, size: tuple[int, int]
):
    context = build_context({"aspect_ratio": "1:1", "resolution": resolution}, {}, media_type=media_type)

    assert (context["width"], context["height"]) == size


def test_object_each_spreads_distinct_keys():
    request = render_request(
        {
            "method": "POST",
            "url": "{{ base_url }}",
            "body": {"$each": {"in": "refs", "as": "ref", "key": "image_{{ index }}", "value": "{{ ref }}"}},
        },
        _context(refs=["a", "b"]),
    )

    assert request.body == {"image_0": "a", "image_1": "b"}


@pytest.mark.parametrize(
    "body",
    [
        {"$each": {"in": "refs", "as": "ref", "key": "image", "value": "{{ ref }}"}},
        {"$each": {"in": "refs", "as": "ref", "key": "image_{{ index }}", "value": "{{ ref }}"}, "image_1": "static"},
    ],
    ids=["repeated-each-key", "each-key-then-static-key"],
)
def test_object_each_key_collision_fails_instead_of_overwriting(body):
    with pytest.raises(TemplateRenderError) as exc_info:
        render_request({"method": "POST", "url": "{{ base_url }}", "body": body}, _context(refs=["a", "b"]))

    assert exc_info.value.code is DefinitionErrorCode.EACH_KEY_DUPLICATE


def test_object_each_with_fixed_key_still_carries_a_single_item():
    request = render_request(
        {
            "method": "POST",
            "url": "{{ base_url }}",
            "body": {"$each": {"in": "refs", "as": "ref", "key": "image", "value": "{{ ref }}"}},
        },
        _context(refs=["a"]),
    )

    assert request.body == {"image": "a"}


@pytest.mark.parametrize("refs", [None, []])
def test_empty_object_each_keeps_sibling_fields(refs):
    body = {
        "$each": {"in": "inputs.refs", "as": "ref", "key": "image_{{ index }}", "value": "{{ ref }}"},
        "model": "wf",
    }
    request = render_request(
        {"method": "POST", "url": "https://example.test", "body": body}, build_context({}, {"refs": refs})
    )
    assert request.body == {"model": "wf"}
