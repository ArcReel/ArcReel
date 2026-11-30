"""自定义调用端点的定义格式：契约 schema 与共享校验器。

``validator.validate_definition`` 是判定一份定义的唯一实现——保存、``validate`` 接口、端点测试
与随版预设的 import 期都走这里，任何一处另写一份判定都会让「保存能过、跑起来报错」重新出现。
它按定义的 ``kind`` 分派；声明式 kind 的结构契约是 ``schema.json``，ComfyUI kind 的实现在
``arcreel_market_core.comfyui``。
"""

from arcreel_market_core.definition_diagnostics import (
    MESSAGE_KEY_PREFIX,
    ROOT_PATH,
    DefinitionDiagnostics,
    DefinitionErrorCode,
    DefinitionIssue,
    message_key,
)

from .jsonpath_subset import JsonPathSubsetError, ParsedJsonPath, parse_json_path
from .kinds import COMFYUI_KIND, DECLARATIVE_KIND
from .media_type import DEFAULT_DECLARATIVE_MEDIA_TYPE, definition_media_type
from .response_extractor import JsonPathEvaluationError, extract_value, map_status, normalize_extract_spec
from .template_engine import (
    AssetData,
    RenderedRequest,
    TemplateRenderError,
    build_context,
    effective_input_encoding,
    encode_inputs,
    render_request,
)
from .validator import (
    CURRENT_SCHEMA_VERSION,
    IMAGE_INPUT_SOURCES,
    current_schema_version,
    load_schema,
    requires_image_input,
    validate_definition,
)
from .versioning import (
    SchemaVersionLevel,
    VersionRelation,
    meets_min_app_version,
    parse_semver,
    schema_version_level,
    version_relation,
)

__all__ = [
    "COMFYUI_KIND",
    "CURRENT_SCHEMA_VERSION",
    "DECLARATIVE_KIND",
    "DEFAULT_DECLARATIVE_MEDIA_TYPE",
    "IMAGE_INPUT_SOURCES",
    "MESSAGE_KEY_PREFIX",
    "ROOT_PATH",
    "AssetData",
    "DefinitionDiagnostics",
    "DefinitionErrorCode",
    "DefinitionIssue",
    "JsonPathEvaluationError",
    "JsonPathSubsetError",
    "ParsedJsonPath",
    "RenderedRequest",
    "SchemaVersionLevel",
    "TemplateRenderError",
    "VersionRelation",
    "build_context",
    "current_schema_version",
    "definition_media_type",
    "effective_input_encoding",
    "encode_inputs",
    "extract_value",
    "load_schema",
    "map_status",
    "meets_min_app_version",
    "message_key",
    "normalize_extract_spec",
    "parse_json_path",
    "parse_semver",
    "render_request",
    "requires_image_input",
    "schema_version_level",
    "validate_definition",
    "version_relation",
]
