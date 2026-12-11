"""能力类失败原因的落库编码与多语言渲染。"""

import json

import httpx2

from arcreel_market_core.video_backend_contract import VideoCapabilityError
from lib.backends.http_status_errors import ArtifactDownloadError, ProviderRejectedError
from lib.generation.task_failure import (
    bound_reason,
    render_failure,
)
from lib.generation.task_failure_encoding import encode_task_failure_message
from lib.i18n import MESSAGES
from lib.i18n import _ as i18n_translate
from tests.factories import make_display_names


def _translator(locale: str):
    """与 ``lib.i18n.get_translator`` 同构：把 locale 绑进去，读侧就是这么调的。"""

    def translate(key: str, **params) -> str:
        return i18n_translate(key, locale=locale, **params)

    return translate


def test_artifact_download_failure_is_eligible_for_retry_download():
    stored = encode_task_failure_message(ArtifactDownloadError(detail="cdn unavailable"))

    assert stored == '[artifact_download_failed] {"detail": "cdn unavailable"}'
    for locale in ("zh", "en", "vi"):
        assert render_failure(stored, _translator(locale), make_display_names(locale)) == MESSAGES[locale][
            "task_fail_artifact_download_failed"
        ].format(detail="cdn unavailable")


def test_provider_rejection_stores_status_and_reason_as_separate_params():
    """上游确定性 4xx：状态码进译文，拒因摘要以独立参数原样留在信封里。"""
    request = httpx2.Request("POST", "https://x/v2?api_key=SECRETKEY")
    exc = ProviderRejectedError(
        "400 response for https://x/v2",
        request=request,
        response=httpx2.Response(400, request=request),
        provider_reason="InvalidParameter: prompt violates the content policy",
    )

    stored = encode_task_failure_message(exc)

    assert json.loads(stored.split("] ", 1)[1]) == {
        "provider_reason": "InvalidParameter: prompt violates the content policy",
        "status": 400,
    }
    assert "SECRETKEY" not in stored
    for locale in ("zh", "en", "vi"):
        rendered = render_failure(stored, _translator(locale), make_display_names(locale))
        assert rendered == MESSAGES[locale]["task_fail_provider_rejected"].format(status=400)
        assert "InvalidParameter" not in rendered


def test_provider_rejection_without_a_reason_still_stores_the_status():
    """摘要缺席（认证类不透传、空响应体）时仍走结构化信封，读侧照常拿到本地化文案。"""
    request = httpx2.Request("POST", "https://x/v2?api_key=SECRETKEY")
    exc = ProviderRejectedError(
        "401 response for https://x/v2",
        request=request,
        response=httpx2.Response(401, request=request),
    )

    stored = encode_task_failure_message(exc)

    assert json.loads(stored.split("] ", 1)[1]) == {"status": 401}
    assert "SECRETKEY" not in stored
    for locale in ("zh", "en", "vi"):
        assert render_failure(stored, _translator(locale), make_display_names(locale)) == MESSAGES[locale][
            "task_fail_provider_rejected"
        ].format(status=401)


def test_bound_reason_shrinks_oversized_non_string_params():
    """非字符串参数撑爆预算时也要留下可解析的信封。

    ``video_duration_invalid`` 回显调用方拒绝的原始配置值，导入或手工编辑的 project.json
    能把它写成一个大数组；JSON 原生类型不经 ``default=str``，没有字符串参数可收窄时旧路径
    会退到裸切片，把信封切在 JSON 中途，读侧解析失败后原样吐出整串机器码。
    """
    stored = encode_task_failure_message(VideoCapabilityError("video_duration_invalid", duration=list(range(2000))))
    assert len(stored) > 2000

    bounded = bound_reason(stored, 2000)

    assert len(bounded) <= 2000
    rendered = render_failure(bounded, _translator("en"), make_display_names("en"))
    assert rendered is not None
    assert rendered != bounded
    assert "video_duration_invalid" not in rendered
