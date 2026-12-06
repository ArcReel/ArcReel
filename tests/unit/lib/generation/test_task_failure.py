"""Unit tests for structured task-failure encoding/rendering."""

import json

import pytest
from sqlalchemy.exc import StatementError

from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError
from lib.generation.generation_result import GenerationAction, problem_from_task_failure
from lib.generation.task_failure import FAILURE_CODE_KEYS, bound_reason, encode_failure, parse_failure, render_failure
from lib.generation.task_failure_encoding import encode_task_failure_message
from lib.i18n import MESSAGES
from lib.i18n import _ as translate_message
from tests.factories import make_display_names


def _translator(locale: str):
    def translate(key: str, **kwargs):
        return translate_message(key, locale=locale, **kwargs)

    return translate


class TestEncodeFailure:
    def test_encode_code_only(self):
        assert encode_failure("restart_lost_image") == "[restart_lost_image]"

    def test_encode_with_params_is_sorted_json(self):
        encoded = encode_failure("provider_unsupported_media", provider_id="grok", media_type="image")
        assert encoded == '[provider_unsupported_media] {"media_type": "image", "provider_id": "grok"}'

    def test_encode_unknown_code_raises(self):
        with pytest.raises(KeyError):
            encode_failure("totally_unknown_code")

    def test_every_known_code_round_trips_through_render(self):
        translate = _translator("en")
        for code in FAILURE_CODE_KEYS:
            encoded = encode_failure(code, provider_id="p", media_type="video", detail="boom")
            rendered = render_failure(encoded, translate, make_display_names("en"))
            assert rendered
            assert not rendered.startswith("["), f"{code} rendered to raw code: {rendered}"

    @pytest.mark.parametrize("locale", ["en", "zh", "vi", "ru"])
    @pytest.mark.parametrize("supported", [(), ("low", "medium")])
    def test_unsupported_reasoning_effort_round_trip(self, locale, supported):
        exc = UnsupportedReasoningEffortError(effort="high", endpoint="openai-chat", supported=supported)
        encoded = encode_task_failure_message(exc)
        assert parse_failure(encoded) == (exc.code, exc.params)
        assert render_failure(encoded, _translator(locale), make_display_names(locale)) == translate_message(
            exc.code, locale=locale, **exc.params
        )

    @pytest.mark.parametrize("locale", ["zh", "en", "ru", "vi"])
    def test_persisted_legacy_ambiguous_submit_renders(self, locale):
        encoded = encode_failure("submit_ambiguous")
        assert parse_failure(encoded) == ("submit_ambiguous", {})
        problem = problem_from_task_failure(encoded)
        assert problem.code == "submit_ambiguous"
        assert problem.action == GenerationAction.NONE
        assert (
            render_failure(encoded, _translator(locale), make_display_names(locale))
            == MESSAGES[locale]["submit_ambiguous"]
        )

    def test_parse_known_code_preserves_params(self):
        encoded = encode_failure("provider_unsupported_media", provider_id="grok", media_type="image")
        assert parse_failure(encoded) == (
            "provider_unsupported_media",
            {"media_type": "image", "provider_id": "grok"},
        )

    @pytest.mark.parametrize("raw", [None, "", "provider failed", '[unknown] {"x": 1}'])
    def test_parse_rejects_non_machine_failures(self, raw: str | None):
        assert parse_failure(raw) is None


class TestRenderKnownCodes:
    @pytest.mark.parametrize("code", [[], {}, None, 42, True])
    @pytest.mark.parametrize("locale", ["zh", "en", "vi"])
    def test_malformed_gap_code_uses_original_message_fallback(self, code, locale):
        encoded = encode_failure(
            "reference_asset_missing",
            missing_text="character: Alice, product: Cup",
            gaps=[
                {"code": "reference_asset_missing", "asset_type": "character", "name": "Alice"},
                {"code": code, "asset_type": "product", "name": "Cup"},
            ],
        )

        assert render_failure(encoded, _translator(locale), make_display_names(locale)) == translate_message(
            "reference_asset_missing", locale=locale, missing_text="character: Alice, product: Cup"
        )

    @pytest.mark.parametrize("locale", ["zh", "en", "ru", "vi"])
    def test_single_reference_gap_localizes_asset_type_and_keeps_machine_gaps(self, locale):
        gaps = [{"code": "reference_asset_missing", "asset_type": "prop", "name": "白瓷杯"}]
        encoded = encode_failure("reference_asset_missing", missing_text="prop: 白瓷杯", gaps=gaps)
        parsed = parse_failure(encoded)
        assert parsed is not None
        code, params = parsed
        assert code == "reference_asset_missing"
        assert params["gaps"] == gaps

        expected_target = translate_message(
            "gap_asset_label",
            locale=locale,
            asset_type=translate_message("asset_type_prop", locale=locale),
            name="白瓷杯",
        )
        rendered = render_failure(encoded, _translator(locale), make_display_names(locale))
        assert rendered == translate_message("reference_asset_missing", locale=locale, missing_text=expected_target)
        assert "prop:" not in rendered
        if locale == "zh":
            assert rendered == "道具「白瓷杯」缺少可用资产图；请先在对应资产页生成资产图"

    @pytest.mark.parametrize("locale", ["zh", "en", "ru", "vi"])
    def test_missing_product_image_offers_original_upload_and_preserves_gaps(self, locale):
        gaps = [
            {"code": "reference_asset_missing", "asset_type": "prop", "name": "Vase"},
            {"code": "reference_asset_missing", "asset_type": "product", "name": "Cup"},
        ]
        encoded = encode_failure("reference_asset_missing", gaps=gaps)
        assert parse_failure(encoded) == ("reference_asset_missing", {"gaps": gaps})
        targets = [
            translate_message(
                "gap_asset_label",
                locale=locale,
                asset_type=translate_message(f"asset_type_{gap['asset_type']}", locale=locale),
                name=gap["name"],
            )
            for gap in gaps
        ]
        assert render_failure(encoded, _translator(locale), make_display_names(locale)) == translate_message(
            "reference_asset_missing_with_product",
            locale=locale,
            missing_text=translate_message("gap_list_separator", locale=locale).join(targets),
        )

    @pytest.mark.parametrize("locale", ["zh", "en", "ru", "vi"])
    def test_mixed_gap_codes_render_each_cause(self, locale):
        encoded = encode_failure(
            "reference_asset_missing",
            missing_text="character: Alice, product: Cup",
            gaps=[
                {"code": "reference_asset_missing", "asset_type": "character", "name": "Alice"},
                {"code": "asset_original_missing", "asset_type": "product", "name": "Cup"},
            ],
        )
        char_target = translate_message(
            "gap_asset_label",
            locale=locale,
            asset_type=translate_message("asset_type_character", locale=locale),
            name="Alice",
        )
        prod_target = translate_message(
            "gap_asset_label",
            locale=locale,
            asset_type=translate_message("asset_type_product", locale=locale),
            name="Cup",
        )
        details = translate_message("gap_multiple_separator", locale=locale).join(
            [
                translate_message("reference_asset_missing", locale=locale, missing_text=char_target),
                translate_message("asset_original_missing", locale=locale, missing_text=prod_target),
            ]
        )

        assert render_failure(encoded, _translator(locale), make_display_names(locale)) == translate_message(
            "generation_input_multiple_gaps", locale=locale, details=details
        )

    def test_renders_per_locale(self):
        encoded = encode_failure("provider_unsupported_media", provider_id="grok", media_type="image")
        assert render_failure(encoded, _translator("zh"), make_display_names("zh")) == "供应商 Grok 不支持 image 生成"
        assert (
            render_failure(encoded, _translator("en"), make_display_names("en"))
            == "Provider Grok does not support image generation"
        )
        vi = render_failure(encoded, _translator("vi"), make_display_names("vi"))
        assert "Grok" in vi
        assert "image" in vi
        assert render_failure(encoded, _translator("zh"), make_display_names("zh")) != render_failure(
            encoded, _translator("en"), make_display_names("en")
        )

    @pytest.mark.parametrize(
        ("params", "expected"),
        [
            (
                {"shutdown_date": "2026-11-24", "successor": "bytedance/doubao-seedream-5-0-pro"},
                "该模型已于 2026-11-24 下线，推荐替代模型为 Seedream 5.0 Pro；",
            ),
            ({"shutdown_date": "2026-11-24"}, "该模型已于 2026-11-24 下线；"),
            ({"successor": "openai/gpt-5.6-sol"}, "该模型已下线，推荐替代模型为 GPT-5.6 Sol；"),
            ({"successor": "acme/never-registered"}, "该模型已下线，推荐替代模型为 acme/never-registered；"),
            ({}, "该模型已下线；"),
        ],
    )
    def test_discontinued_model_omits_what_the_entry_does_not_record(self, params, expected):
        """下线报错写明下线日期与后继（条目显示名）；条目没有登记的那一句整句省去，不留空占位。"""
        encoded = encode_failure(
            "model_discontinued", provider="ark", model="doubao-seedream-5-0-lite-260128", **params
        )
        rendered = render_failure(encoded, _translator("zh"), make_display_names("zh"))
        assert rendered is not None
        assert expected in rendered
        assert "{" not in rendered

    def test_renders_code_only(self):
        encoded = encode_failure("restart_lost_image")
        zh = render_failure(encoded, _translator("zh"), make_display_names("zh"))
        en = render_failure(encoded, _translator("en"), make_display_names("en"))
        assert zh
        assert en
        assert zh != en
        assert "[" not in zh

    def test_detail_param_is_interpolated_untranslated(self):
        encoded = encode_failure("resume_expired_detail", detail="HTTP 404 job gone")
        zh = render_failure(encoded, _translator("zh"), make_display_names("zh"))
        en = render_failure(encoded, _translator("en"), make_display_names("en"))
        assert "HTTP 404 job gone" in zh
        assert "HTTP 404 job gone" in en

    def test_locale_neutral_detail_is_rendered_with_the_outer_failure_locale(self):
        encoded = encode_failure(
            "declarative_template_render_failed",
            detail={"key": "val_ce_enum_map_value_missing", "params": {"name": "duration", "value": "5"}},
        )

        assert render_failure(encoded, _translator("en"), make_display_names("en")) == (
            "Endpoint request rendering failed: enum_maps.duration has no entry for '5'"
        )
        assert render_failure(encoded, _translator("zh"), make_display_names("zh")) == (
            "调用端点请求渲染失败：enum_maps.duration 缺少 '5' 的映射"
        )
        assert render_failure(encoded, _translator("vi"), make_display_names("vi")) == (
            "Không thể kết xuất yêu cầu endpoint: enum_maps.duration không có ánh xạ cho '5'"
        )

    def test_jsonpath_evaluation_detail_is_rendered_with_the_outer_failure_locale(self):
        encoded = encode_failure(
            "declarative_response_extract_failed",
            detail={"key": "val_ce_jsonpath_evaluation_failed", "params": {"path_expression": "$[?@.a == 1e400]"}},
        )

        assert render_failure(encoded, _translator("en"), make_display_names("en")) == (
            "Endpoint response extraction failed: Could not evaluate extraction path: $[?@.a == 1e400]"
        )


class TestCascadeBlockedDependency:
    def test_renders_nested_structured_reason(self):
        inner = encode_failure("restart_lost_image")
        outer = encode_failure("cascade_blocked_dependency", dependency_task_id="task-1", reason=inner)
        rendered = render_failure(outer, _translator("zh"), make_display_names("zh"))
        assert "task-1" in rendered
        assert "[" not in rendered
        assert render_failure(inner, _translator("zh"), make_display_names("zh")) in rendered

    def test_renders_nested_raw_text_reason(self):
        outer = encode_failure("cascade_blocked_dependency", dependency_task_id="task-1", reason="boom")
        rendered = render_failure(outer, _translator("en"), make_display_names("en"))
        assert "task-1" in rendered
        assert "boom" in rendered

    def test_renders_per_locale(self):
        inner = encode_failure("restart_lost_image")
        outer = encode_failure("cascade_blocked_dependency", dependency_task_id="task-1", reason=inner)
        rendered = {
            locale: render_failure(outer, _translator(locale), make_display_names(locale))
            for locale in ("zh", "en", "vi")
        }
        for locale, text in rendered.items():
            assert render_failure(inner, _translator(locale), make_display_names(locale)) in text
            assert "task-1" in text
            assert "[" not in text
        assert len(set(rendered.values())) == 3

    def test_renders_double_nested_cascade(self):
        level1 = encode_failure("cascade_blocked_dependency", dependency_task_id="task-1", reason="boom")
        level2 = encode_failure("cascade_blocked_dependency", dependency_task_id="task-2", reason=level1)
        rendered = render_failure(level2, _translator("en"), make_display_names("en"))
        assert "task-1" in rendered
        assert "task-2" in rendered
        assert "boom" in rendered
        assert "[" not in rendered


class TestBoundReason:
    def test_returns_unchanged_when_within_limit(self):
        assert bound_reason("boom", 100) == "boom"

    def test_truncates_raw_text_when_over_limit(self):
        assert bound_reason("x" * 200, 100) == "x" * 100

    def test_shrinks_longest_string_param_of_structured_reason(self):
        reason = encode_failure("resume_expired_detail", detail="x" * 1900)
        bounded = bound_reason(reason, 500)
        assert len(bounded) <= 500
        rendered = render_failure(bounded, _translator("en"), make_display_names("en"))
        assert rendered is not None
        assert "[" not in rendered

    def test_shrunk_structured_reason_still_round_trips_through_render(self):
        reason = encode_failure("resume_expired_detail", detail="y" * 3000)
        bounded = bound_reason(reason, 200)
        assert len(bounded) <= 200
        rendered = render_failure(bounded, _translator("zh"), make_display_names("zh"))
        assert rendered is not None
        assert "[" not in rendered
        assert "resume_expired_detail" not in rendered

    @pytest.mark.parametrize("locale", ["zh", "en", "vi"])
    def test_preserves_oversized_nested_diagnostic_for_locale_rendering(self, locale):
        path_expression = f"$.{'member' * 500}[?@.a == 1e400]"
        reason = encode_failure(
            "declarative_response_extract_failed",
            detail={
                "key": "val_ce_jsonpath_evaluation_failed",
                "params": {"path_expression": path_expression},
            },
        )

        bounded = bound_reason(reason, 2000)

        assert len(bounded) <= 2000
        parsed = parse_failure(bounded)
        assert parsed is not None
        detail = parsed[1]["detail"]
        assert detail["key"] == "val_ce_jsonpath_evaluation_failed"
        assert detail["params"]["path_expression"]
        rendered = render_failure(bounded, _translator(locale), make_display_names(locale))
        assert rendered is not None
        assert "val_ce_jsonpath_evaluation_failed" not in rendered
        assert '"key"' not in rendered

    @pytest.mark.parametrize("locale", ["zh", "en", "vi"])
    @pytest.mark.parametrize("name_length", [120, 5000])
    def test_bounded_generation_gaps_keep_each_cause_machine_readable(self, locale, name_length):
        gaps = [{"code": "script_prompt_pending", "asset_type": None, "name": "E1S1"}]
        gaps.extend(
            {
                "code": "reference_asset_missing",
                "asset_type": "character",
                "name": f"Character-{index}-" + "x" * name_length,
            }
            for index in range(30)
        )
        gaps.append({"code": "asset_original_missing", "asset_type": "product", "name": "Product"})
        reason = encode_failure("script_prompt_pending", segment_id="E1S1", missing_text="x" * 500, gaps=gaps)

        bounded = bound_reason(reason, 2000)

        assert len(bounded) <= 2000
        parsed = parse_failure(bounded)
        assert parsed is not None
        kept = parsed[1]["gaps"]
        assert isinstance(kept, list)
        assert {gap["code"] for gap in kept} == {gap["code"] for gap in gaps}
        assert len(kept) + parsed[1]["gaps_omitted"] == len(gaps)
        rendered = render_failure(bounded, _translator(locale), make_display_names(locale))
        assert rendered is not None
        assert "Character-0-" in rendered
        assert "Product" in rendered
        assert str(parsed[1]["gaps_omitted"]) in rendered

    @pytest.mark.parametrize("locale", ["zh", "en", "ru", "vi"])
    def test_bounded_single_code_gaps_preserve_all_missing_targets(self, locale):
        gaps = [
            {"code": "reference_asset_missing", "asset_type": "character", "name": f"Char-{index:02d}"}
            for index in range(24)
        ]
        missing_text = ", ".join(f"character: Char-{index:02d}" for index in range(24))
        reason = encode_failure("reference_asset_missing", missing_text=missing_text, gaps=gaps)

        bounded = bound_reason(reason, 2000)

        assert len(bounded) <= 2000
        parsed = parse_failure(bounded)
        assert parsed is not None
        assert parsed[1]["gaps_omitted"] == 23
        rendered = render_failure(bounded, _translator(locale), make_display_names(locale))
        assert rendered is not None
        assert "Char-00" in rendered
        assert "Char-23" in rendered

    @pytest.mark.parametrize("locale", ["zh", "en", "ru", "vi"])
    def test_bounded_single_code_gaps_without_missing_text_report_omitted_count(self, locale):
        encoded = encode_failure(
            "reference_asset_missing",
            gaps=[{"code": "reference_asset_missing", "asset_type": "character", "name": "Char-00"}],
            gaps_omitted=23,
        )
        rendered = render_failure(encoded, _translator(locale), make_display_names(locale))
        assert rendered is not None
        assert "Char-00" in rendered
        assert "23" in rendered


class TestPassthrough:
    @pytest.mark.parametrize("wrapper", ["none", "cause", "context", "cycle"])
    @pytest.mark.parametrize("locale", ["zh", "en", "vi", "ru"])
    def test_database_error_renders_generic_message_without_sql(self, locale, wrapper):
        exc = StatementError("database failed", "INSERT INTO api_calls VALUES (:secret)", {"secret": "private"}, None)
        if wrapper != "none":
            outer = RuntimeError(str(exc))
            if wrapper == "context":
                outer.__context__ = exc
            else:
                outer.__cause__ = exc
            if wrapper == "cycle":
                exc.__cause__ = outer
            exc = outer
        encoded = encode_task_failure_message(exc)
        assert encoded == "[internal_server_error]"
        assert render_failure(encoded, _translator(locale), make_display_names(locale)) == translate_message(
            "internal_server_error", locale=locale
        )

    def test_none_and_empty(self):
        assert render_failure(None, _translator("en"), make_display_names("en")) is None
        assert render_failure("", _translator("en"), make_display_names("en")) == ""

    def test_raw_exception_text_passthrough(self):
        raw = "RuntimeError: provider returned 500"
        assert render_failure(raw, _translator("en"), make_display_names("en")) == raw

    def test_legacy_chinese_row_passthrough(self):
        legacy = "供应商 grok 不支持 image 生成"
        assert render_failure(legacy, _translator("en"), make_display_names("en")) == legacy

    def test_legacy_bracket_prefix_with_chinese_tail_passthrough(self):
        legacy = "[restart_lost] image 任务无法接续，需手动重试以避免重复计费"
        assert render_failure(legacy, _translator("en"), make_display_names("en")) == legacy

    def test_unknown_bracket_code_passthrough(self):
        msg = '[some_future_code] {"x": 1}'
        assert render_failure(msg, _translator("en"), make_display_names("en")) == msg

    def test_malformed_json_params_passthrough(self):
        msg = "[provider_unsupported_media] {not valid json"
        assert render_failure(msg, _translator("en"), make_display_names("en")) == msg

    def test_non_object_json_params_passthrough(self):
        msg = "[provider_unsupported_media] [1, 2, 3]"
        assert render_failure(msg, _translator("en"), make_display_names("en")) == msg

    def test_detail_with_braces_does_not_break_format(self):
        encoded = encode_failure("resume_unsupported_detail", detail="weird {placeholder} text")
        rendered = render_failure(encoded, _translator("en"), make_display_names("en"))
        assert "weird {placeholder} text" in rendered


def _aio_rpc_error(code, details: str):
    import grpc

    return grpc.aio.AioRpcError(
        code=code,
        initial_metadata=grpc.aio.Metadata(),
        trailing_metadata=grpc.aio.Metadata(),
        details=details,
        debug_error_string=f"UNKNOWN:Error received from peer {details}",
    )


def test_grpc_invalid_argument_encodes_as_provider_rejection():
    """xAI 走 gRPC：确定性拒绝按 HTTP 等价状态码结构化落库，不落 AioRpcError 的调试表示。"""
    import grpc

    exc = _aio_rpc_error(grpc.StatusCode.INVALID_ARGUMENT, "`reference_images` is not supported for this model.")

    stored = encode_task_failure_message(exc)

    assert "AioRpcError" not in stored
    assert json.loads(stored.split("] ", 1)[1]) == {
        "provider_reason": "`reference_images` is not supported for this model.",
        "status": 400,
    }
    for locale in ("zh", "en", "vi"):
        rendered = render_failure(stored, _translator(locale), make_display_names(locale))
        assert rendered == MESSAGES[locale]["task_fail_provider_rejected"].format(status=400)


def test_grpc_unauthenticated_drops_details():
    """认证失败的详情可能回显凭证，与 HTTP 401 同口径只落状态码。"""
    import grpc

    stored = encode_task_failure_message(_aio_rpc_error(grpc.StatusCode.UNAUTHENTICATED, "bad key xai-SECRET"))

    assert json.loads(stored.split("] ", 1)[1]) == {"status": 401}
    assert "SECRET" not in stored


def test_grpc_transient_error_is_not_classified_as_rejection():
    """瞬态码（限流、不可用）不是确定性拒绝，不套 provider_rejected 的「修改输入」。"""
    import grpc

    stored = encode_task_failure_message(_aio_rpc_error(grpc.StatusCode.UNAVAILABLE, "Socket closed"))

    assert not stored.startswith("[provider_rejected]")


@pytest.mark.parametrize("locale", ["zh", "en", "vi", "ru"])
def test_missing_text_default_encodes_params_and_renders_guidance(locale: str) -> None:
    from lib.config.resolver import NoAvailableProviderError
    from lib.generation.generation_result import problem_from_task_failure

    encoded = encode_task_failure_message(NoAvailableProviderError("固定中文诊断", media_type="text"))
    assert parse_failure(encoded) == ("text_default_model_not_set", {"media_type": "text"})
    assert problem_from_task_failure(encoded).action.value == "configure_default_model"
    assert render_failure(encoded, _translator(locale), make_display_names(locale)) == translate_message(
        "text_default_model_not_set", locale=locale
    )
