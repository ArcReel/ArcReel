"""声明式定义共享校验器：合法定义放行，违规定义产出定位到字段的结构化诊断。"""

from typing import Any

import pytest
from definition_factories import custom_endpoint_definition, error_codes, image_endpoint_definition

from arcreel_market_core.endpoint_definition import (
    DefinitionDiagnostics,
    DefinitionErrorCode,
    message_key,
    validate_definition,
)
from arcreel_market_core.validation_messages import code_translator


@pytest.mark.parametrize(("required", "declared_t2v"), [(True, False), (False, True)])
def test_text_to_video_declaration_matching_required_inputs_is_accepted(required: bool, declared_t2v: bool):
    definition = custom_endpoint_definition()
    definition["inputs"]["first_frame"]["required"] = required
    definition["capabilities"]["text_to_video"] = declared_t2v

    assert validate_definition(definition).valid


@pytest.mark.parametrize(("required", "declared_t2v"), [(True, True), (False, False)])
def test_declared_text_to_video_must_match_required_inputs(required: bool, declared_t2v: bool):
    """显式位与必需图输入两向一致：声明支持文生却要求图、声明不支持却不要求图都是错。"""
    definition = custom_endpoint_definition()
    definition["inputs"]["first_frame"]["required"] = required
    definition["capabilities"]["text_to_video"] = declared_t2v

    assert ("capabilities.text_to_video", "capability_incoherent") in error_codes(validate_definition(definition))


@pytest.mark.parametrize(
    ("changes", "path"),
    [
        ({"reference_audio_mode": "direct", "max_reference_audio_count": 0}, "capabilities.reference_audio_mode"),
        ({"reference_audio_per_image": True}, "capabilities.reference_audio_per_image"),
        (
            {"first_frame": False, "first_frame_ratio_adaptive_only": True},
            "capabilities.first_frame_ratio_adaptive_only",
        ),
    ],
)
def test_capability_group_rejects_incoherent_combinations(changes: dict[str, object], path: str):
    definition = custom_endpoint_definition()
    definition["capabilities"].update(changes)

    assert (path, "capability_incoherent") in error_codes(validate_definition(definition))


def _first(diagnostics: DefinitionDiagnostics, code: DefinitionErrorCode) -> tuple[str, str]:
    matches = [(issue.path, issue.code.value) for issue in diagnostics.errors if issue.code is code]
    assert matches, f"{code.value} 未出现，实际诊断：{error_codes(diagnostics)}"
    return matches[0]


def _full_featured() -> dict[str, Any]:
    """把可选构造全部用上的一份定义：$each、$when、派生尺寸、二次取件、失败路径、JSON-in-string。"""
    definition = custom_endpoint_definition()
    definition["inputs"]["refs"] = {"source": "reference_images", "encoding": "base64"}
    definition["inputs"]["tail"] = {"source": "end_image", "encoding": "data_uri"}
    definition["submit"]["body"]["images"] = [
        {"$each": {"in": "inputs.refs", "as": "ref", "item": {"url": "{{ ref }}", "order": "{{ index }}"}}}
    ]
    definition["submit"]["body"]["tail"] = {
        "$when": "tail",
        "image": "{{ inputs.tail }}",
        "size": "{{ width }}x{{ height }}",
    }
    definition["capabilities"].update({"last_frame": True, "max_reference_images": 4})
    definition["poll"]["extract"]["failure"] = ["$.base_resp[?@.status_code != 0].status_msg"]
    definition["poll"]["extract"]["result_id"] = ["$.file_id"]
    definition["poll"]["extract"]["usage"] = {"duration_seconds": {"paths": ["$.usage.seconds"], "accept": "scalar"}}
    definition["result"] = {
        "method": "GET",
        "url": "{{ base_url }}/v1/files/{{ result_id }}",
        "extract": {"video_url": [{"path": "$.data.result_json", "json_decode": True, "then": ["$.download_url"]}]},
    }
    return definition


def test_video_exclusions_accept_slot_groups_and_reject_unavailable_inputs():
    definition = _full_featured()
    definition["capabilities"]["exclusive_inputs"] = [
        ["first_frame", "reference_images"],
        ["first_frame", "last_frame", "reference_images"],
    ]
    assert validate_definition(definition).valid

    definition["capabilities"]["exclusive_inputs"] = [["first_frame", "reference_audio"]]
    assert ("capabilities.exclusive_inputs[0][1]", "capability_incoherent") in error_codes(
        validate_definition(definition)
    )

    image = image_endpoint_definition()
    image["capabilities"]["exclusive_inputs"] = []
    assert ("capabilities.exclusive_inputs", "media_type_field_not_allowed") in error_codes(validate_definition(image))


@pytest.mark.parametrize(
    "groups",
    [
        "first_frame",
        ["first_frame", "last_frame"],
        [[]],
        [["first_frame"]],
        [["first_frame", "first_frame"]],
        [["start_image", "reference_images"]],
        [["first_frame", "reference_audio_files"]],
        [["text_to_video", "last_frame"]],
    ],
)
def test_invalid_exclusive_inputs_are_located_in_capabilities(groups):
    definition = _full_featured()
    definition["capabilities"]["exclusive_inputs"] = groups
    errors = validate_definition(definition).errors
    assert errors
    assert all(issue.path.startswith("capabilities.exclusive_inputs") for issue in errors)


class TestAcceptedDefinitions:
    def test_credential_free_endpoint_may_leave_auth_empty(self):
        definition = custom_endpoint_definition()
        definition["auth"] = {}
        assert validate_definition(definition).valid

    def test_response_body_itself_may_be_the_value(self):
        definition = custom_endpoint_definition()
        definition["submit"]["extract"]["task_id"] = ["$"]
        assert validate_definition(definition).valid

    def test_secondary_retrieval_may_be_the_only_source_of_the_video_url(self):
        """产物地址由 result 节取时，轮询不必再编一条 video_url 路径。"""
        definition = _full_featured()
        del definition["poll"]["extract"]["video_url"]
        diagnostics = validate_definition(definition)
        assert diagnostics.valid, error_codes(diagnostics)


class TestStructuralIssues:
    def test_missing_required_field_points_at_its_container(self):
        definition = custom_endpoint_definition()
        del definition["meta"]["author"]
        assert _first(validate_definition(definition), DefinitionErrorCode.MISSING_FIELD) == (
            "meta",
            "missing_field",
        )

    @pytest.mark.parametrize("field", ["schema_version", "meta_version"])
    def test_version_with_trailing_newline_is_rejected(self, field: str):
        """Python 的 `$` 会放过末尾换行，semver 另有一条禁换行的判定兜住。"""
        definition = custom_endpoint_definition()
        if field == "schema_version":
            definition["schema_version"] = "1.0.0\n"
        else:
            definition["meta"]["version"] = "0.1.0\n"
        assert validate_definition(definition).errors

    @pytest.mark.parametrize("value", ["ok\r\nInjected: yes", "ok\nInjected: yes"])
    def test_header_value_with_line_break_is_rejected(self, value: str):
        """字段值里的换行是另起一个头；HTTP 客户端本就会拒，保存时先拦下。"""
        definition = custom_endpoint_definition()
        definition["submit"]["headers"] = {"X-Client": value}
        assert validate_definition(definition).errors

    def test_header_name_with_trailing_newline_is_rejected(self):
        """换行不是 tchar；Python 的 `$` 会放过末尾换行，故另有一条禁换行的判定。"""
        definition = custom_endpoint_definition()
        definition["submit"]["headers"] = {"X-Client\n": "arcreel"}
        assert validate_definition(definition).errors

    def test_poll_must_extract_the_video_url_without_secondary_retrieval(self):
        """没有 result 节时产物地址只能从轮询响应取，缺了就无处可取。"""
        definition = custom_endpoint_definition()
        del definition["poll"]["extract"]["video_url"]
        assert _first(validate_definition(definition), DefinitionErrorCode.MISSING_FIELD)[0] == "poll.extract"

    @pytest.mark.parametrize("hint", ["http://", "http:// bad", "https://api.example ", "https://a b"])
    def test_unusable_base_url_hint_is_rejected(self, hint: str):
        definition = custom_endpoint_definition()
        definition["meta"]["hints"] = {"base_url": hint}
        assert validate_definition(definition).errors, f"{hint} 应被结构层拦下"

    def test_negative_reference_audio_budget_is_rejected(self):
        """负的音频总时长上限会让每个非空音频请求都超限，端点接受了却什么也生成不了。"""
        definition = custom_endpoint_definition()
        definition["capabilities"]["max_reference_audio_total_seconds"] = -1
        diagnostics = validate_definition(definition)
        assert diagnostics.errors, "负的时长上限应被结构层拦下"

    @pytest.mark.parametrize("field_path", [("meta", "homepage"), ("meta", "hints", "base_url")])
    def test_non_http_url_hint_is_rejected(self, field_path: tuple[str, ...]):
        """`format: uri` 在 jsonschema 里只是注解（未装 uri 检查器时恒为真），闸门是同处的 pattern。"""
        definition = custom_endpoint_definition()
        container: Any = definition
        for key in field_path[:-1]:
            container = container.setdefault(key, {})
        container[field_path[-1]] = "not a uri"
        diagnostics = validate_definition(definition)
        assert diagnostics.errors, f"{'.'.join(field_path)} 非 http(s) 应被结构层拦下"


class TestCredentialWriteSite:
    def test_api_key_may_not_leave_the_auth_section(self):
        definition = custom_endpoint_definition()
        definition["submit"]["body"]["api_key"] = "{{ api_key }}"
        assert _first(validate_definition(definition), DefinitionErrorCode.API_KEY_OUTSIDE_AUTH) == (
            "submit.body.api_key",
            "api_key_outside_auth",
        )

    def test_request_header_may_not_shadow_the_auth_header(self):
        definition = custom_endpoint_definition()
        definition["submit"]["headers"] = {"authorization": "Bearer leaked"}
        assert _first(validate_definition(definition), DefinitionErrorCode.AUTH_HEADER_CONFLICT) == (
            "submit.headers.authorization",
            "auth_header_conflict",
        )

    def test_url_may_not_carry_the_auth_query_parameter(self):
        definition = custom_endpoint_definition()
        definition["auth"] = {"query": {"token": "{{ api_key }}"}}
        definition["submit"]["url"] = "{{ base_url }}/v1/video/create?token=inline"
        assert _first(validate_definition(definition), DefinitionErrorCode.AUTH_QUERY_CONFLICT) == (
            "submit.url",
            "auth_query_conflict",
        )

    def test_percent_encoded_url_query_still_collides(self):
        """按服务端解析后的名字比对：`%74oken` 解码即 `token`，同一参数会被写两遍。"""
        definition = custom_endpoint_definition()
        definition["auth"] = {"query": {"token": "{{ api_key }}"}}
        definition["submit"]["url"] = "{{ base_url }}/v1/video/create?%74oken=inline"
        assert _first(validate_definition(definition), DefinitionErrorCode.AUTH_QUERY_CONFLICT)[0] == "submit.url"

    def test_plus_encoded_url_query_still_collides(self):
        """查询串里的 `+` 解析为空格：`api+key` 与 `api key` 是同一个参数。"""
        definition = custom_endpoint_definition()
        definition["auth"] = {"query": {"api key": "{{ api_key }}"}}
        definition["submit"]["url"] = "{{ base_url }}/v1/video/create?api+key=inline"
        assert _first(validate_definition(definition), DefinitionErrorCode.AUTH_QUERY_CONFLICT)[0] == "submit.url"

    @pytest.mark.parametrize("path", ["auth", "submit"])
    def test_case_colliding_header_names_are_rejected(self, path: str):
        """HTTP 头名不区分大小写：同一张表里写两种大小写，两条会一起发出去。"""
        definition = custom_endpoint_definition()
        if path == "auth":
            definition["auth"] = {"headers": {"Authorization": "Bearer {{ api_key }}", "authorization": "x"}}
        else:
            definition["submit"]["headers"] = {"X-Client": "arcreel", "x-client": "dup"}
        assert _first(validate_definition(definition), DefinitionErrorCode.HEADER_NAME_DUPLICATE)[0].startswith(path)

    def test_non_empty_auth_must_write_the_credential(self):
        definition = custom_endpoint_definition()
        definition["auth"] = {"headers": {"X-Client": "arcreel"}}
        assert _first(validate_definition(definition), DefinitionErrorCode.AUTH_WITHOUT_API_KEY) == (
            "auth",
            "auth_without_api_key",
        )


class TestPlaceholderScope:
    @pytest.mark.parametrize(
        "template",
        [
            "{{ prompt | upper }}",
            "{{ inputs.first_frame[0] }}",
            "{{ prompt",
            "{{ 'literal' }}",
        ],
    )
    def test_malformed_placeholder_is_reported(self, template: str):
        """格式只认裸变量：写成 Jinja 那样不会被当占位符，不报就会原样发给供应商。"""
        definition = custom_endpoint_definition()
        definition["submit"]["body"]["prompt"] = template
        diagnostics = validate_definition(definition)
        assert _first(diagnostics, DefinitionErrorCode.MALFORMED_PLACEHOLDER)[0] == "submit.body.prompt"


class TestExtractionPaths:
    @pytest.mark.parametrize(
        ("path_expression", "code"),
        [
            ("$..url", DefinitionErrorCode.JSONPATH_RECURSIVE_DESCENT),
            ("$['url','uri']", DefinitionErrorCode.JSONPATH_UNION),
            ("$.data[0:9:2].url", DefinitionErrorCode.JSONPATH_SLICE_STEP),
            ("$.data[?length(@.url) > 0]", DefinitionErrorCode.JSONPATH_FUNCTION_EXTENSION),
        ],
    )
    def test_forbidden_construct_is_reported_at_its_slot(self, path_expression: str, code: DefinitionErrorCode):
        definition = custom_endpoint_definition()
        definition["poll"]["extract"]["video_url"] = ["$.video_url", path_expression]
        assert _first(validate_definition(definition), code) == ("poll.extract.video_url[1]", code.value)

    def test_object_paths_include_the_paths_array_and_the_path_field(self):
        definition = custom_endpoint_definition()
        definition["poll"]["extract"]["status"] = {"paths": [{"path": "$..s", "json_decode": True}]}

        assert error_codes(validate_definition(definition)) == [
            ("poll.extract.status.paths[0].path", "jsonpath_recursive_descent")
        ]

    def test_forbidden_construct_inside_a_json_decode_suffix_is_reported(self):
        definition = custom_endpoint_definition()
        definition["poll"]["extract"]["video_url"] = [
            {"path": "$.data.payload", "json_decode": True, "then": ["$..url"]}
        ]
        assert _first(validate_definition(definition), DefinitionErrorCode.JSONPATH_RECURSIVE_DESCENT)[0] == (
            "poll.extract.video_url[0].then[0]"
        )

    def test_usage_paths_are_checked_too(self):
        definition = custom_endpoint_definition()
        definition["poll"]["extract"]["usage"] = {"duration_seconds": ["$..seconds"]}
        assert _first(validate_definition(definition), DefinitionErrorCode.JSONPATH_RECURSIVE_DESCENT)[0] == (
            "poll.extract.usage.duration_seconds[0]"
        )


class TestWarnings:
    def test_a_literal_credential_beside_the_placeholder_is_only_a_warning(self):
        definition = custom_endpoint_definition()
        definition["auth"] = {
            "headers": {
                "Authorization": "Bearer {{ api_key }}",
                "X-Backup-Key": "sk-live-9f8e7d6c5b4a39281706",
            }
        }
        diagnostics = validate_definition(definition)
        assert diagnostics.valid
        assert [issue.code for issue in diagnostics.warnings] == [DefinitionErrorCode.AUTH_LITERAL_CREDENTIAL]
        assert diagnostics.warnings[0].path == "auth.headers.X-Backup-Key"

    def test_placeholder_and_short_static_auth_values_do_not_look_like_credentials(self):
        definition = custom_endpoint_definition()
        definition["auth"]["headers"]["X-Api-Version"] = "2024-06-01"
        definition["auth"]["headers"]["X-Client"] = "arcreel-desktop-production-build"
        assert not validate_definition(definition).warnings


class TestDiagnosticPayload:
    def test_payload_carries_path_code_and_rendered_message(self):
        definition = custom_endpoint_definition()
        definition["submit"]["body"]["api_key"] = "{{ api_key }}"

        payload = validate_definition(definition).to_payload(code_translator)

        assert payload["errors"][0]["path"] == "submit.body.api_key"
        assert payload["errors"][0]["code"] == "api_key_outside_auth"
        assert payload["errors"][0]["message"].startswith(message_key(DefinitionErrorCode.API_KEY_OUTSIDE_AUTH))

    def test_removed_field_message_embeds_its_reason_through_the_same_translator(self):
        definition = custom_endpoint_definition()
        definition["poll"]["interval_seconds"] = 5

        payload = validate_definition(definition).to_payload(code_translator)

        assert "reason=val_ce_removed_reason_polling_policy" in payload["errors"][0]["message"]

    def test_jsonschema_detail_is_a_constraint_template(self):
        definition = custom_endpoint_definition()
        definition["submit"]["url"] = " "

        payload = validate_definition(definition).to_payload(code_translator)

        assert payload["errors"][0]["code"] == "invalid_value"
        assert "val_ce_schema_format_constraint" in payload["errors"][0]["message"]

    def test_jsonschema_fallback_detail_is_a_constraint_template(self):
        definition = custom_endpoint_definition()
        definition["schema_version"] = "1.0.0\n"

        payload = validate_definition(definition).to_payload(code_translator)

        assert payload["errors"][0]["code"] == "schema_violation"
        assert "detail=val_ce_schema_forbidden_constraint" in payload["errors"][0]["message"]


def _with_reference_images(limit: object) -> dict[str, Any]:
    definition = custom_endpoint_definition()
    definition["inputs"]["refs"] = {"source": "reference_images", "encoding": "base64"}
    definition["submit"]["body"]["images"] = [{"$each": {"in": "inputs.refs", "as": "ref", "item": "{{ ref }}"}}]
    definition["capabilities"]["max_reference_images"] = limit
    return definition


def test_array_each_cannot_silently_discard_a_sibling_input():
    definition = _with_reference_images(2)
    body = definition["submit"]["body"]
    body["images"][0]["cover"] = body.pop("image")

    diagnostics = validate_definition(definition)
    assert any(
        issue.path == "submit.body.images[0]" and issue.code == "unknown_field" and issue.params["field"] == "cover"
        for issue in diagnostics.errors
    )
    assert ("inputs.first_frame", "input_not_referenced") in error_codes(diagnostics)


@pytest.mark.parametrize("alias", ["index", "inputs"])
def test_array_each_must_preserve_access_to_index_and_inputs(alias):
    definition = _with_reference_images(2)
    body = definition["submit"]["body"]
    body["images"][0]["$each"].update({"as": alias, "item": body.pop("image")})

    assert error_codes(validate_definition(definition)) == [("submit.body.images[0].$each.as", "each_alias_reserved")]


@pytest.mark.parametrize("limit", [1, 1.0])
def test_integral_float_reference_limit_counts_as_its_integer(limit: object):
    """schema 的 integer 放行 1.0，一致性校验按同一口径把它当作 1。"""
    assert validate_definition(_with_reference_images(limit)).errors == ()


@pytest.mark.parametrize("limit", [0, 0.0])
def test_zero_reference_limit_turns_the_capability_off(limit: object):
    assert ("capabilities.max_reference_images", "capability_input_without_declaration") in error_codes(
        validate_definition(_with_reference_images(limit))
    )


@pytest.mark.parametrize("limit", [1.5, True])
def test_non_integer_reference_limit_is_rejected(limit: object):
    diagnostics = validate_definition(_with_reference_images(limit))

    assert not diagnostics.valid
    assert any(path == "capabilities.max_reference_images" for path, _ in error_codes(diagnostics))


class TestUrlInputEncoding:
    @pytest.mark.parametrize("source", ["start_image", "end_image", "reference_images"])
    def test_url_encoding_is_accepted_on_image_input_slots(self, source: str):
        definition = custom_endpoint_definition()
        definition["submit"]["body"].pop("image", None)
        if source == "start_image":
            definition["inputs"] = {"first": {"source": "start_image", "encoding": "url"}}
            definition["submit"]["body"]["image_url"] = "{{ inputs.first }}"
            definition["capabilities"] = {"first_frame": True}
        elif source == "end_image":
            definition["inputs"] = {"tail": {"source": "end_image", "encoding": "url"}}
            definition["submit"]["body"]["tail_url"] = "{{ inputs.tail }}"
            definition["capabilities"] = {"last_frame": True}
        else:
            definition["inputs"] = {"refs": {"source": "reference_images", "encoding": "url"}}
            definition["submit"]["body"]["images"] = [
                {"$each": {"in": "inputs.refs", "as": "ref", "item": "{{ ref }}"}}
            ]
            definition["capabilities"] = {"max_reference_images": 4}

        diagnostics = validate_definition(definition)

        assert diagnostics.valid
        assert diagnostics.errors == ()

    def test_url_encoding_is_rejected_on_reference_audio_files(self):
        definition = custom_endpoint_definition()
        definition["inputs"] = {"voices": {"source": "reference_audio_files", "encoding": "url"}}
        definition["submit"]["body"]["voices"] = [{"$each": {"in": "inputs.voices", "as": "v", "item": "{{ v }}"}}]
        definition["capabilities"] = {"reference_audio_mode": "direct", "max_reference_audio_count": 2}

        diagnostics = validate_definition(definition)

        assert not diagnostics.valid
        assert ("inputs.voices.encoding", "input_encoding_not_allowed") in error_codes(diagnostics)
