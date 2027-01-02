"""服务层共享的后端标识校验。"""

from lib.backends.providers import is_agent_provider
from lib.catalog import query as catalog
from lib.config.model_setting_keys import MODEL_SETTING_MEDIA_TYPES
from lib.config.registry import PROVIDER_REGISTRY
from lib.infra.api_errors import BadRequestError


def validate_backend_value(value: str, field_name: str) -> None:
    """校验 ``provider/model`` 格式的 backend 字段值。

    只接受 ``provider/model`` 完整形态，provider 部分须是规范 provider id（``PROVIDER_REGISTRY`` 的 key、``custom-`` 前缀或图片专用的 ``agent-<id>``）。legacy provider 名
    （``gemini``/``aistudio``/``vertex``/``seedance``）一律拒绝——它们是待清除的历史数据，由一次性项目迁移
    转为规范 id 后即不再被接受。

    额外校验模型目录内登记模型的 ``media_type`` 与 ``field_name``（经 ``MODEL_SETTING_MEDIA_TYPES``）期望的
    一致（如 image字段不接受 video 模型）；只对模型目录内登记的内置模型判定，目录外
    （自定义供应商等）无逐模型能力事实，放行交由供应商 API 把关，不做猜测。

    Raises:
        BadRequestError: 格式不合法、provider 不在注册表中、为 legacy 名、或 media_type 不匹配。
            字段名只进诊断信息，不进面向使用者的摘要。
    """
    provider_id, _, model_id = value.partition("/")
    if not model_id.strip():
        raise BadRequestError("invalid_backend_format").with_diagnostic(f"field: {field_name}")
    expected_media_type = MODEL_SETTING_MEDIA_TYPES.get(field_name)
    if expected_media_type == "image" and is_agent_provider(provider_id):
        return
    if provider_id not in PROVIDER_REGISTRY and not provider_id.startswith("custom-"):
        raise BadRequestError("unknown_provider", value=provider_id).with_diagnostic(f"field: {field_name}")
    if expected_media_type is not None:
        model_info = catalog.get_model(provider_id, model_id)
        if model_info is not None and model_info.media_type != expected_media_type:
            raise BadRequestError(
                "backend_media_type_mismatch",
                provider=provider_id,
                model=model_id,
                expected=expected_media_type,
                actual=model_info.media_type,
            ).with_diagnostic(f"field: {field_name}")
