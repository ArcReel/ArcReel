"""预览请求与验证响应：不外发一个字节的两种端点测试。"""

from __future__ import annotations

import base64
import json

import pytest

from arcreel_market_core.endpoint_definition import AssetData
from lib.custom_provider.endpoint_test import (
    EndpointTestAssets,
    EndpointTestCredentials,
    EndpointTestDefinitionError,
    EndpointTestParameters,
    check_response,
    parse_response_body,
    preview_request,
    stage_report_payload,
)
from lib.i18n import _
from tests.factories import custom_endpoint_definition, image_endpoint_definition
from tests.fakes import PNG_BYTES
from tests.http_capture import capture_http

PARAMETERS = EndpointTestParameters(model="demo-v1", prompt="一只猫", duration_seconds=5, aspect_ratio="9:16")
CREDENTIALS = EndpointTestCredentials(base_url="https://api.example.com", api_key="sk-secret-key-1234")


class TestCostsNothing:
    """两种模式的卖点就是不外发：出站被 capture_http() 全量拦截，任何一次请求都会当场抛错。"""

    def test_preview_sends_no_request(self):
        with capture_http() as router:
            preview_request(custom_endpoint_definition(), PARAMETERS, credentials=CREDENTIALS)

        assert router.calls.call_count == 0

    def test_checking_a_response_sends_no_request(self):
        with capture_http() as router:
            check_response(custom_endpoint_definition(), "poll", {"status": "completed"})

        assert router.calls.call_count == 0


class TestPreviewRequest:
    def test_renders_submit_and_poll_from_the_definition(self):
        preview = preview_request(custom_endpoint_definition(), PARAMETERS, credentials=CREDENTIALS)

        assert preview.submit.method == "POST"
        assert preview.submit.url == "https://api.example.com/v1/video/create"
        assert isinstance(preview.submit.body, dict)
        assert preview.submit.body["prompt"] == "一只猫"
        assert preview.submit.body["duration"] == 5
        assert preview.result is None

    def test_a_versioned_base_url_previews_the_same_url_the_runtime_would_send(self):
        """定义带显式版本段时，配置末尾的版本段被剥掉——与运行时 backend 同一份归一化。"""
        credentials = EndpointTestCredentials(base_url="https://api.example.com/v1", api_key="sk-secret-key-1234")

        preview = preview_request(custom_endpoint_definition(), PARAMETERS, credentials=credentials)

        assert preview.submit.url == "https://api.example.com/v1/video/create"

    def test_a_versioned_poll_url_strips_the_configured_version_segment_too(self):
        """提交写死绝对地址、只有轮询引用带版本段的 base_url：剥版本段的判定看整份定义。"""
        definition = custom_endpoint_definition()
        definition["submit"] = {**definition["submit"], "url": "https://fixed.example.com/video/create"}
        credentials = EndpointTestCredentials(base_url="https://api.example.com/v1", api_key="sk-secret-key-1234")

        preview = preview_request(definition, PARAMETERS, credentials=credentials)

        assert preview.poll.url == "https://api.example.com/v1/video/fetch/{{ task_id }}"

    def test_masks_the_api_key_everywhere_it_was_rendered(self):
        preview = preview_request(custom_endpoint_definition(), PARAMETERS, credentials=CREDENTIALS)

        assert preview.submit.headers["Authorization"] == "Bearer ****1234"
        assert "sk-secret-key-1234" not in str(preview.submit.headers) + preview.submit.url

    def test_masks_credentials_carried_in_the_query_string(self):
        definition = custom_endpoint_definition(auth={"query": {"key": "{{ api_key }}"}})

        preview = preview_request(definition, PARAMETERS, credentials=CREDENTIALS)

        assert preview.submit.url.endswith("key=****1234")

    def test_a_short_key_does_not_rewrite_matching_substrings_elsewhere(self):
        """打码值渲染前就落在凭证注入点上：host / model / prompt 里恰好相同的子串不得被改写。"""
        credentials = EndpointTestCredentials(base_url="https://test.example.com", api_key="test")
        parameters = EndpointTestParameters(
            model="test-model", prompt="test prompt", duration_seconds=5, aspect_ratio="9:16"
        )

        preview = preview_request(custom_endpoint_definition(), parameters, credentials=credentials)

        assert preview.submit.headers["Authorization"] == "Bearer ****"
        assert preview.submit.url == "https://test.example.com/v1/video/create"
        assert isinstance(preview.submit.body, dict)
        assert preview.submit.body["model"] == "test-model"
        assert preview.submit.body["prompt"] == "test prompt"

    def test_keeps_task_id_unrendered_in_the_polling_request(self):
        preview = preview_request(custom_endpoint_definition(), PARAMETERS, credentials=CREDENTIALS)

        assert preview.poll.url == "https://api.example.com/v1/video/fetch/{{ task_id }}"

    def test_without_credentials_falls_back_to_hints_and_keeps_the_key_placeholder(self):
        definition = custom_endpoint_definition()
        definition["meta"] = {**definition["meta"], "hints": {"base_url": "https://hinted.example.com"}}

        preview = preview_request(definition, PARAMETERS)

        assert preview.submit.url == "https://hinted.example.com/v1/video/create"
        assert preview.submit.headers["Authorization"] == "Bearer {{ api_key }}"

    def test_replaces_uploaded_assets_with_a_size_summary(self):
        assets = EndpointTestAssets(by_source={"start_image": AssetData("image/png", b"x" * 2048)})

        preview = preview_request(custom_endpoint_definition(), PARAMETERS, credentials=CREDENTIALS, assets=assets)

        assert isinstance(preview.submit.body, dict)
        assert preview.submit.body["image"] == "<data:image/png;base64, 2048 bytes>"

    def test_missing_assets_can_render_like_the_runtime(self):
        """测试连接的结果体记录真发形状：缺席的可选素材按运行时口径整字段省略，不放占位摘要。"""
        preview = preview_request(
            custom_endpoint_definition(), PARAMETERS, credentials=CREDENTIALS, placeholder_missing_assets=False
        )

        assert isinstance(preview.submit.body, dict)
        assert "image" not in preview.submit.body

    def test_missing_assets_still_show_the_field(self):
        """占位摘要不能省：留空会让整串占位符把字段删掉，预览出的形状就与真发时不同。"""
        preview = preview_request(custom_endpoint_definition(), PARAMETERS, credentials=CREDENTIALS)

        assert isinstance(preview.submit.body, dict)
        assert "start_image" in preview.submit.body["image"]

    def test_render_failure_reports_a_diagnostic_on_the_failing_section(self):
        definition = custom_endpoint_definition()
        definition["enum_maps"] = {"duration": {"10": 10}}

        with pytest.raises(EndpointTestDefinitionError) as exc_info:
            preview_request(definition, PARAMETERS, credentials=CREDENTIALS)

        issue = exc_info.value.diagnostics.errors[0]
        assert issue.path == "submit"
        assert issue.code.value == "enum_map_value_missing"
        assert issue.to_payload(lambda key, **params: _(key, locale="en", **params))["message"] == (
            "enum_maps.duration has no entry for '5'"
        )


class TestCheckResponse:
    def test_reports_each_path_of_the_priority_array(self):
        definition = custom_endpoint_definition()
        definition["poll"]["extract"]["video_url"] = ["$.data.url", "$.video_url"]

        report = check_response(definition, "poll", {"status": "completed", "video_url": "https://cdn/v.mp4"})

        video = next(field for field in report.fields if field.key == "video_url")
        assert [attempt.matched for attempt in video.attempts] == [False, True]
        assert video.value == "https://cdn/v.mp4"

    def test_maps_the_provider_status_through_the_definition_dictionary(self):
        report = check_response(custom_endpoint_definition(), "poll", {"status": "processing"})

        assert report.raw_status == "processing"
        assert report.status == "running"

    def test_reads_the_submit_stage_by_its_own_rule(self):
        """提交节没有状态可读，判据是取不取得到 task_id。"""
        report = check_response(custom_endpoint_definition(), "submit", {"task_id": "job-1"})

        assert report.task_id == "job-1"
        assert report.status is None

    def test_a_missing_task_id_surfaces_the_provider_error(self):
        report = check_response(custom_endpoint_definition(), "submit", {"error": {"message": "quota exceeded"}})

        assert report.task_id is None
        assert report.error == "quota exceeded"

    def test_failure_path_overrides_a_healthy_looking_status(self):
        definition = custom_endpoint_definition()
        definition["poll"]["extract"]["failure"] = ["$.fail_reason"]

        report = check_response(definition, "poll", {"status": "processing", "fail_reason": "nsfw"})

        assert report.status == "failed"

    def test_rejects_a_stage_the_definition_does_not_declare(self):
        with pytest.raises(EndpointTestDefinitionError):
            check_response(custom_endpoint_definition(), "result", {"video_url": "https://cdn/v.mp4"})

    def test_a_raw_string_body_is_parsed_as_json_when_it_can_be(self):
        report = check_response(custom_endpoint_definition(), "poll", parse_response_body('{"status": "completed"}'))

        assert report.status == "succeeded"

    def test_jsonpath_evaluation_failure_is_rendered_in_the_requested_locale(self):
        definition = custom_endpoint_definition()
        definition["poll"]["extract"]["status"] = ["$[?@.a == 1e400]"]

        with pytest.raises(EndpointTestDefinitionError) as exc_info:
            check_response(definition, "poll", {"a": 1})

        issue = exc_info.value.diagnostics.errors[0]
        assert issue.code.value == "jsonpath_evaluation_failed"
        assert issue.to_payload(lambda key, **params: _(key, locale="en", **params))["message"] == (
            "Could not evaluate extraction path: $[?@.a == 1e400]"
        )


class TestImageDefinition:
    """图片定义的预览与验证：按图片的变量渲染请求，按图片的产物字段判读响应。"""

    def test_preview_renders_the_image_request_with_image_resolution_tiers(self):
        parameters = EndpointTestParameters(model="gpt-image-2", prompt="一座灯塔", aspect_ratio="1:1", resolution="2K")

        preview = preview_request(image_endpoint_definition(), parameters, credentials=CREDENTIALS)

        assert preview.submit.url == "https://api.example.com/v1/images/generations"
        assert preview.submit.body == {"model": "gpt-image-2", "prompt": "一座灯塔", "size": "1440x1440"}
        assert preview.poll.url == "https://api.example.com/v1/tasks/{{ task_id }}"

    def test_check_reads_the_image_url_and_maps_the_task_status(self):
        body = {
            "code": 200,
            "data": {"status": "completed", "result": {"images": [{"url": ["https://cdn.test/a.png"]}]}},
        }

        report = check_response(image_endpoint_definition(), "poll", body)

        assert report.status == "succeeded"
        assert report.image_url == "https://cdn.test/a.png"
        assert report.video_url is None

    @pytest.mark.parametrize("prefix", ["", "data:image/png;base64,"])
    def test_check_reports_a_base64_image_by_its_size_only(self, prefix: str):
        definition = image_endpoint_definition()
        definition["poll"]["extract"]["image_b64"] = ["$.data.result.images[0].b64_json"]
        encoded = base64.b64encode(PNG_BYTES).decode("ascii")
        body = {"data": {"status": "completed", "result": {"images": [{"b64_json": prefix + encoded}]}}}

        payload = stage_report_payload(check_response(definition, "poll", body))

        image_field = next(field for field in payload["fields"] if field["key"] == "image_b64")
        assert image_field["value"] == {"image_bytes": len(PNG_BYTES)}
        assert [attempt["value"] for attempt in image_field["attempts"]] == [{"image_bytes": len(PNG_BYTES)}]
        assert payload["image_bytes"] == len(PNG_BYTES)
        assert encoded not in json.dumps(payload)

    def test_check_flags_a_base64_hit_that_is_not_an_image(self):
        definition = image_endpoint_definition()
        definition["poll"]["extract"]["image_b64"] = ["$.data.b64_json"]
        body = {"data": {"status": "completed", "b64_json": "not base64!"}}

        payload = stage_report_payload(check_response(definition, "poll", body))

        image_field = next(field for field in payload["fields"] if field["key"] == "image_b64")
        assert image_field["value"] == {"image_bytes": None}
        assert payload["image_bytes"] is None

    @pytest.mark.parametrize("value", ["0123456789abcdef0123456789abcdef", "SUCCESS"])
    def test_check_flags_decodable_base64_that_is_not_an_image(self, value: str):
        definition = image_endpoint_definition()
        definition["poll"]["extract"]["image_b64"] = ["$.data.b64_json"]
        body = {"data": {"status": "completed", "b64_json": value}}

        payload = stage_report_payload(check_response(definition, "poll", body))

        image_field = next(field for field in payload["fields"] if field["key"] == "image_b64")
        assert image_field["value"] == {"image_bytes": None}
        assert payload["image_bytes"] is None


class TestUrlEncodingPreview:
    def test_offline_preview_renders_example_placeholder_urls_without_upload(self):
        definition = custom_endpoint_definition(
            inputs={
                "first_frame": {"source": "start_image", "encoding": "url"},
                "refs": {"source": "reference_images", "encoding": "url"},
            },
            capabilities={"first_frame": True, "max_reference_images": 4},
        )
        definition["submit"]["body"] = {
            "model": "{{ model }}",
            "prompt": "{{ prompt }}",
            "first": "{{ inputs.first_frame }}",
            "refs": [{"$each": {"in": "inputs.refs", "as": "ref", "item": "{{ ref }}"}}],
        }

        preview = preview_request(definition, PARAMETERS, credentials=CREDENTIALS)

        assert preview.submit.body == {
            "model": PARAMETERS.model,
            "prompt": PARAMETERS.prompt,
            "first": "https://example.com/arcreel-preview/start_image.png",
            "refs": ["https://example.com/arcreel-preview/reference_images_1.png"],
        }

    def test_preview_with_uploaded_assets_uses_example_urls_and_drops_when_not_placeholdered(self):
        definition = custom_endpoint_definition(
            inputs={"first_frame": {"source": "start_image", "encoding": "url"}},
            capabilities={"first_frame": True},
        )
        definition["submit"]["body"] = {"model": "{{ model }}", "first": "{{ inputs.first_frame }}"}
        uploaded = EndpointTestAssets(by_source={"start_image": AssetData("image/jpeg", b"fake-jpeg")})

        with_asset = preview_request(definition, PARAMETERS, credentials=CREDENTIALS, assets=uploaded)
        without_placeholder = preview_request(
            definition, PARAMETERS, credentials=CREDENTIALS, placeholder_missing_assets=False
        )

        assert with_asset.submit.body == {
            "model": PARAMETERS.model,
            "first": "https://example.com/arcreel-preview/start_image.jpg",
        }
        assert without_placeholder.submit.body == {"model": PARAMETERS.model}
