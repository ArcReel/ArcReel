"""Unit tests for structured task-failure encoding/rendering."""

import ast
import importlib
import inspect
import json
import textwrap
from collections.abc import Mapping
from pathlib import Path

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


_REPO_ROOT = Path(__file__).resolve().parents[4]
_CODE_SCAN_ROOTS = ("lib", "server")
_ENCODER_NAMES = frozenset({"encode_failure", "_try_encode_failure"})


def _dotted_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted_name(node.value)
        return f"{parent}.{node.attr}" if parent else None
    return None


def _flatten_type_exprs(node: ast.expr) -> set[str]:
    if (dotted := _dotted_name(node)) is not None:
        return {dotted}
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _flatten_type_exprs(node.left) | _flatten_type_exprs(node.right)
    if isinstance(node, ast.Tuple):
        names: set[str] = set()
        for elt in node.elts:
            names |= _flatten_type_exprs(elt)
        return names
    return set()


def _resolve_imports(tree: ast.Module, rel_path: str) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    pkg_parts = rel_path.removesuffix(".py").split("/")[:-1]
    from_imports: dict[str, tuple[str, str]] = {}
    mod_imports: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg_parts[: len(pkg_parts) - (node.level - 1)]
                mod = ".".join((*base, node.module)) if node.module else ".".join(base)
            else:
                mod = node.module or ""
            for alias in node.names:
                if alias.name == "*":
                    continue
                from_imports[alias.asname or alias.name] = (mod, alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    mod_imports[alias.asname] = alias.name
                else:
                    parts = alias.name.split(".")
                    for idx in range(1, len(parts) + 1):
                        prefix = ".".join(parts[:idx])
                        mod_imports[prefix] = prefix
    return from_imports, mod_imports


def _resolve_exception_class(
    dotted: str,
    from_imports: Mapping[str, tuple[str, str]],
    mod_imports: Mapping[str, str],
) -> type[BaseException] | None:
    parts = dotted.split(".")
    obj: object = None
    if len(parts) == 1:
        if parts[0] not in from_imports:
            return None
        mod_name, attr_name = from_imports[parts[0]]
        obj = getattr(importlib.import_module(mod_name), attr_name, None)
    elif parts[0] in from_imports:
        mod_name, attr_name = from_imports[parts[0]]
        parent_mod = f"{mod_name}.{attr_name}" if mod_name else attr_name
        try:
            obj = importlib.import_module(parent_mod)
        except ImportError:
            obj = getattr(importlib.import_module(mod_name), attr_name, None)
        for attr in parts[1:]:
            obj = getattr(obj, attr, None)
    else:
        for idx in range(len(parts) - 1, 0, -1):
            prefix = ".".join(parts[:idx])
            if prefix in mod_imports:
                obj = importlib.import_module(mod_imports[prefix])
                for attr in parts[idx:]:
                    obj = getattr(obj, attr, None)
                break
    return obj if isinstance(obj, type) and issubclass(obj, BaseException) else None


def _body_encodes_exc_code(body: list[ast.stmt], encoder_aliases: frozenset[str]) -> bool:
    for node in ast.walk(ast.Module(body=body, type_ignores=[])):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            is_encoder = node.func.id in encoder_aliases
        elif isinstance(node.func, ast.Attribute):
            is_encoder = node.func.attr in _ENCODER_NAMES
        else:
            is_encoder = False
        if not is_encoder:
            continue
        code_expr = next((kw.value for kw in node.keywords if kw.arg == "code"), None)
        if code_expr is None and node.args:
            code_expr = node.args[0]
        if code_expr is not None and any(
            isinstance(sub, ast.Attribute) and sub.attr == "code" for sub in ast.walk(code_expr)
        ):
            return True
    return False


def _discover_code_encoded_exceptions_in_source(source: str, rel_path: str) -> dict[str, type[BaseException]]:
    """从单个模块中自动发现经 ``encode_failure(exc.code)`` / ``_try_encode_failure(exc.code)`` 编码的异常类。"""
    tree = ast.parse(source, filename=rel_path)
    from_imports, mod_imports = _resolve_imports(tree, rel_path)
    encoder_aliases = frozenset(
        {
            *_ENCODER_NAMES,
            *(local for local, (_, orig) in from_imports.items() if orig in _ENCODER_NAMES),
        }
    )
    discovered: dict[str, type[BaseException]] = {}
    for node in ast.walk(tree):
        candidates: set[str] = set()
        if isinstance(node, ast.If) and _body_encodes_exc_code(node.body, encoder_aliases):
            for test_node in ast.walk(node.test):
                if (
                    isinstance(test_node, ast.Call)
                    and isinstance(test_node.func, ast.Name)
                    and test_node.func.id == "isinstance"
                    and len(test_node.args) == 2
                ):
                    candidates |= _flatten_type_exprs(test_node.args[1])
        elif (
            isinstance(node, ast.ExceptHandler)
            and node.type is not None
            and _body_encodes_exc_code(node.body, encoder_aliases)
        ):
            candidates |= _flatten_type_exprs(node.type)
        for dotted in candidates:
            cls = _resolve_exception_class(dotted, from_imports, mod_imports)
            if cls is not None:
                discovered[cls.__name__] = cls
    return discovered


def _discover_code_encoded_exceptions() -> dict[str, type[BaseException]]:
    """扫描 ``lib/`` 与 ``server/`` 源码，自动发现全部按 ``.code`` 编码失败的入口与异常类。"""
    discovered: dict[str, type[BaseException]] = {}
    for root_name in _CODE_SCAN_ROOTS:
        for path in sorted((_REPO_ROOT / root_name).rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            if not any(tok in source for tok in _ENCODER_NAMES):
                continue
            rel = path.relative_to(_REPO_ROOT).as_posix()
            discovered.update(_discover_code_encoded_exceptions_in_source(source, rel))
    return discovered


def _static_string_values(node: ast.expr, consts: dict[str, str]) -> list[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.Name) and node.id in consts:
        return [consts[node.id]]
    if isinstance(node, ast.IfExp):
        return _static_string_values(node.body, consts) + _static_string_values(node.orelse, consts)
    return []


def _module_string_constants(tree: ast.Module, imports: dict[str, tuple[str, str]]) -> dict[str, str]:
    consts: dict[str, str] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            if isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                consts[stmt.targets[0].id] = stmt.value.value
        elif (
            isinstance(stmt, ast.AnnAssign)
            and isinstance(stmt.target, ast.Name)
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str)
        ):
            consts[stmt.target.id] = stmt.value.value
    for local_name, (mod_name, attr_name) in imports.items():
        if local_name in consts or not mod_name or not attr_name.isupper():
            continue
        try:
            val = getattr(importlib.import_module(mod_name), attr_name, None)
        except Exception:
            continue
        if isinstance(val, str):
            consts[local_name] = val
    return consts


def _scan_unregistered_failure_codes(
    source: str,
    rel_path: str,
    *,
    code_param_exceptions: frozenset[str],
    registered: Mapping[str, str] = FAILURE_CODE_KEYS,
) -> list[str]:
    tree = ast.parse(source, filename=rel_path)
    from_imports, _ = _resolve_imports(tree, rel_path)
    consts = _module_string_constants(tree, from_imports)
    target_names = code_param_exceptions | _ENCODER_NAMES
    aliases: dict[str, str] = {name: name for name in target_names}
    for local_name, (_, orig_name) in from_imports.items():
        if orig_name in target_names:
            aliases[local_name] = orig_name

    unregistered: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            canonical = aliases.get(node.func.id)
        elif isinstance(node.func, ast.Attribute):
            canonical = node.func.attr if node.func.attr in target_names else None
        else:
            canonical = None
        if canonical is None:
            continue
        code_expr = next((kw.value for kw in node.keywords if kw.arg == "code"), None)
        if code_expr is None and node.args:
            code_expr = node.args[0]
        if code_expr is None:
            continue
        unregistered.extend(
            (node.lineno, f"{rel_path}:{node.lineno} {canonical}({code!r})")
            for code in _static_string_values(code_expr, consts)
            if code not in registered
        )
    return [msg for _, msg in sorted(unregistered)]


class TestStructuredFailureCodeRegistry:
    def test_all_encoded_exception_codes_and_direct_encode_calls_are_registered(self) -> None:
        discovered = _discover_code_encoded_exceptions()
        assert {"VertexCredentialsError", "ComfyuiError", "ImageCapabilityError", "VideoCapabilityError"} <= set(
            discovered
        ), f"自动发现的编码异常集合不完整: {sorted(discovered)}"

        missing: list[str] = []
        code_param_exceptions: set[str] = set()
        for cls_name, cls in sorted(discovered.items()):
            cls_code = getattr(cls, "code", None)
            if isinstance(cls_code, str) and cls_code not in FAILURE_CODE_KEYS:
                missing.append(f"{cls_name}.code={cls_code!r}")
            sig = inspect.signature(cls.__init__)
            if "code" in sig.parameters:
                code_param_exceptions.add(cls_name)
                default = sig.parameters["code"].default
                if isinstance(default, str) and default not in FAILURE_CODE_KEYS:
                    missing.append(f"{cls_name}.__init__(code={default!r})")
            try:
                init_src = inspect.getsource(cls.__init__)
            except (OSError, TypeError):
                init_src = ""
            if init_src:
                init_tree = ast.parse(textwrap.dedent(init_src))
                for node in ast.walk(init_tree):
                    target = None
                    value = None
                    if isinstance(node, ast.Assign) and len(node.targets) == 1:
                        target, value = node.targets[0], node.value
                    elif isinstance(node, ast.AnnAssign) and node.value is not None:
                        target, value = node.target, node.value
                    if (
                        isinstance(target, ast.Attribute)
                        and isinstance(target.value, ast.Name)
                        and target.value.id == "self"
                        and target.attr == "code"
                        and value is not None
                    ):
                        missing.extend(
                            f"{cls_name}.__init__ self.code={lit!r}"
                            for lit in _static_string_values(value, {})
                            if lit not in FAILURE_CODE_KEYS
                        )

        frozen_targets = frozenset(code_param_exceptions)
        scan_tokens = frozen_targets | _ENCODER_NAMES
        for root_name in _CODE_SCAN_ROOTS:
            for path in sorted((_REPO_ROOT / root_name).rglob("*.py")):
                src = path.read_text(encoding="utf-8")
                if not any(tok in src for tok in scan_tokens):
                    continue
                rel = path.relative_to(_REPO_ROOT).as_posix()
                missing.extend(_scan_unregistered_failure_codes(src, rel, code_param_exceptions=frozen_targets))

        assert missing == [], f"以下结构化失败码未登记进 FAILURE_CODE_KEYS: {missing}"

    def test_discovery_handles_arbitrary_encoder_modules_and_qualified_types(self) -> None:
        sample_encoder = """
import lib.custom_provider.comfyui.failures as cf
from lib.backends import gemini_shared as gs
from lib.generation.task_failure import encode_failure as enc

def handle(exc: Exception) -> str:
    if isinstance(exc, gs.VertexCredentialsError):
        return enc(exc.code, **exc.params)
    try:
        raise exc
    except cf.ComfyuiError as caught:
        return enc(caught.code, **caught.params)
"""
        discovered = _discover_code_encoded_exceptions_in_source(sample_encoder, "server/custom_encoder.py")
        assert set(discovered) == {"VertexCredentialsError", "ComfyuiError"}
        sample_call = """
from lib.backends.gemini_shared import VertexCredentialsError
raise VertexCredentialsError("unregistered_from_third_encoder", "boom")
"""
        findings = _scan_unregistered_failure_codes(
            sample_call,
            "lib/caller.py",
            code_param_exceptions=frozenset(discovered),
        )
        assert findings == ["lib/caller.py:3 VertexCredentialsError('unregistered_from_third_encoder')"]

    def test_scanner_catches_unregistered_codes_across_call_forms(self) -> None:
        sample = """
from lib.backends.gemini_shared import VertexCredentialsError as VCE
from lib.backends import gemini_shared as gs
from lib.generation.task_failure import encode_failure as enc

BAD_CONST = "unregistered_const_code"

def trigger(flag: bool):
    if flag:
        raise VCE("unregistered_vertex_code", "boom")
    raise VertexCredentialsError(code=BAD_CONST, message="boom")

def via_module():
    raise gs.VertexCredentialsError("unregistered_module_code", "boom")

def direct(flag: bool):
    return enc("unregistered_direct_a" if flag else "unregistered_direct_b")
"""
        findings = _scan_unregistered_failure_codes(
            sample,
            "lib/sample.py",
            code_param_exceptions=frozenset({"VertexCredentialsError"}),
        )
        assert findings == [
            "lib/sample.py:10 VertexCredentialsError('unregistered_vertex_code')",
            "lib/sample.py:11 VertexCredentialsError('unregistered_const_code')",
            "lib/sample.py:14 VertexCredentialsError('unregistered_module_code')",
            "lib/sample.py:17 encode_failure('unregistered_direct_a')",
            "lib/sample.py:17 encode_failure('unregistered_direct_b')",
        ]
