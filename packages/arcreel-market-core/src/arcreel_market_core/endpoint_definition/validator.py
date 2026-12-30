"""端点定义的共享校验器：保存、validate 接口、端点测试与 import 期唯一的判定实现。

入口 :func:`validate_definition` 先过容器层（是对象、有 ``kind``、``kind`` 有校验实现），再按
``kind`` 分派——名录外的 kind 在容器层就被结构化拒绝，不会走进某一种 kind 的规则里报出一串与
真正问题无关的次生错误。

声明式 kind 的两层闸门合起来才算通过：``schema.json`` 管结构（字段集、类型、枚举），本模块管
语义——占位符只能引用声明过的变量、凭证只从 ``auth`` 节写入、能力声明与实际引用的素材两向一致、
每条取值路径落在 JSONPath 受限子集内。两层的产出统一成 :class:`DefinitionIssue`，消费方拿到的
永远是同一套码。

纯逻辑：不碰数据库、不发请求、不读环境，输入是一份已解析的 JSON 值。
"""

import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, fields
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

from jsonschema import Draft202012Validator

from arcreel_market_core.auth_section import (
    check_auth_section,
    duplicate_header_issues,
    malformed_placeholders,
    placeholder_names,
)
from arcreel_market_core.comfyui.validator import (
    CURRENT_SCHEMA_VERSION as COMFYUI_SCHEMA_VERSION,
)
from arcreel_market_core.comfyui.validator import (
    validate_comfyui_definition,
)
from arcreel_market_core.definition_diagnostics import (
    DefinitionDiagnostics,
    DefinitionErrorCode,
    DefinitionIssue,
    join_path,
)
from arcreel_market_core.definition_schema_errors import most_specific, translate_schema_error
from arcreel_market_core.video_backend_contract import (
    ProviderJobStatus,
    ReferenceAudioMode,
    VideoCapabilities,
    audio_capability_pair_is_coherent,
)

from .jsonpath_subset import JsonPathSubsetError, parse_json_path
from .kinds import COMFYUI_KIND, DECLARATIVE_KIND
from .media_type import definition_media_type
from .template_engine import IMAGE_INPUT_SOURCES, enum_map_key

SCHEMA_PATH = Path(__file__).parent / "schema.json"

CURRENT_SCHEMA_VERSION = "1.3.0"

BASE_VARIABLES = frozenset(
    {
        "base_url",
        "model",
        "prompt",
        "duration",
        "aspect_ratio",
        "resolution",
        "generate_audio",
        "seed",
        "width",
        "height",
    }
)

ENUM_MAP_VARIABLES = frozenset({"duration", "aspect_ratio", "resolution", "generate_audio"})

DEFAULT_VALUE_TYPES: dict[str, type] = {
    "duration": int,
    "aspect_ratio": str,
    "resolution": str,
    "generate_audio": bool,
    "seed": int,
}

# 请求槽位 → (启用该槽位的能力字段，模板素材来源)
VIDEO_INPUT_SLOTS: Mapping[str, tuple[str, str]] = {
    "first_frame": ("first_frame", "start_image"),
    "last_frame": ("last_frame", "end_image"),
    "reference_images": ("max_reference_images", "reference_images"),
    "reference_audio": ("reference_audio_mode", "reference_audio_files"),
}

VIDEO_CAPABILITY_FIELDS = frozenset(field.name for field in fields(VideoCapabilities))


@dataclass(frozen=True)
class MediaTypeRules:
    """一种媒体类型的定义可用的字段集合。

    ``schema.json`` 收各媒体类型的并集，本表按定义声明的 ``media_type`` 收窄：写了另一种媒体
    类型才有的字段，报 ``media_type_field_not_allowed`` 而不是笼统的未知字段或未声明变量，
    写定义的人才知道错在媒体类型上。
    """

    variables: frozenset[str]
    enum_map_variables: frozenset[str]
    default_value_types: Mapping[str, type]
    input_sources: frozenset[str]
    capabilities: frozenset[str]
    artifact_keys: tuple[str, ...]
    usage_extract: bool
    required_capabilities: tuple[str, ...]


MEDIA_TYPE_RULES: Mapping[str, MediaTypeRules] = {
    "video": MediaTypeRules(
        variables=BASE_VARIABLES,
        enum_map_variables=ENUM_MAP_VARIABLES,
        default_value_types=DEFAULT_VALUE_TYPES,
        input_sources=frozenset(source for _, source in VIDEO_INPUT_SLOTS.values()),
        capabilities=VIDEO_CAPABILITY_FIELDS,
        artifact_keys=("video_url",),
        usage_extract=True,
        required_capabilities=(),
    ),
    "image": MediaTypeRules(
        variables=frozenset({"base_url", "model", "prompt", "aspect_ratio", "resolution", "seed", "width", "height"}),
        enum_map_variables=frozenset({"aspect_ratio", "resolution"}),
        default_value_types={"aspect_ratio": str, "resolution": str, "seed": int},
        input_sources=frozenset({"reference_images"}),
        capabilities=frozenset({"text_to_image", "image_to_image", "max_reference_images"}),
        artifact_keys=("image_url", "image_b64"),
        usage_extract=False,
        required_capabilities=("text_to_image", "image_to_image"),
    ),
}

_ALL_VARIABLES = frozenset().union(*(rules.variables for rules in MEDIA_TYPE_RULES.values()))
_ALL_ENUM_MAP_VARIABLES = frozenset().union(*(rules.enum_map_variables for rules in MEDIA_TYPE_RULES.values()))
_ALL_DEFAULTABLE_VARIABLES = frozenset().union(*(rules.default_value_types for rules in MEDIA_TYPE_RULES.values()))
_ALL_ARTIFACT_KEYS = frozenset().union(*(rules.artifact_keys for rules in MEDIA_TYPE_RULES.values()))

LIST_INPUT_SOURCES = frozenset({"reference_images", "reference_audio_files"})


def requires_image_input(inputs: Mapping[str, Any] | None) -> bool:
    """该定义描述的请求形状是否必须带图——``capabilities.text_to_video`` 的推导来源。

    校验器的一致性检查、能力合成与 spec 投影三处共读本函数：``text_to_video`` 是从请求形状推导
    出来的位，定义里的显式声明只是一份冗余断言（不一致时保存期即报 ``capability_incoherent``）。
    任一消费方改从 ``capabilities`` 节直接取值，就会对不声明该位的合法定义得出与请求形状相反的
    结论。
    """
    return any(
        isinstance(declaration, Mapping)
        and declaration.get("required") is True
        and declaration.get("source") in IMAGE_INPUT_SOURCES
        for declaration in (inputs or {}).values()
    )


CANONICAL_STATUSES = frozenset(
    {
        ProviderJobStatus.QUEUED.value,
        ProviderJobStatus.RUNNING.value,
        ProviderJobStatus.SUCCEEDED.value,
        ProviderJobStatus.FAILED.value,
    }
)

REMOVED_FIELD_REASONS: Mapping[str, str] = {
    "query": "val_ce_removed_reason_request_query",
    "success_status_codes": "val_ce_removed_reason_status_codes",
    "retry_status_codes": "val_ce_removed_reason_status_codes",
    "expired_status_codes": "val_ce_removed_reason_status_codes",
    "interval_seconds": "val_ce_removed_reason_polling_policy",
    "timeout_seconds": "val_ce_removed_reason_polling_policy",
    "source": "val_ce_removed_reason_extract_source",
    "duration_seconds": "val_ce_removed_reason_extract_usage_keys",
    "mime_types": "val_ce_removed_reason_mime_types",
}


@cache
def load_schema() -> dict[str, Any]:
    """读入并缓存 ``schema.json``。对外公开，供文档站、Agent skill 与前端取同一份契约。"""
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


@cache
def _schema_validator() -> Draft202012Validator:
    schema = load_schema()
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def validate_definition(document: object) -> DefinitionDiagnostics:
    """校验一份定义 JSON：先过容器层，再按 ``kind`` 分派到该 kind 的校验实现。

    容器层只认 ``kind``，其余字段一概不看：不同 kind 的定义不同构，用某一种 kind 的 schema 去
    判另一种只会报出一串与真正问题无关的次生错误。
    """
    container = tuple(_container_issues(document))
    if container or not isinstance(document, dict):
        return DefinitionDiagnostics(errors=container)
    return _KIND_VALIDATORS[str(document["kind"])](document)


def _validate_declarative(document: Mapping[str, Any]) -> DefinitionDiagnostics:
    """声明式定义的两层闸门。

    结构层有错时不再跑语义层：占位符与能力检查都以字段形状成立为前提，在残缺结构上继续跑只会
    产出误导性的次生错误。
    """
    structural = tuple(_structural_issues(document))
    if structural:
        return DefinitionDiagnostics(errors=structural)
    checker = _SemanticChecker(document)
    checker.run()
    return DefinitionDiagnostics(errors=tuple(checker.errors), warnings=tuple(checker.warnings))


_KIND_VALIDATORS: Mapping[str, Callable[[Mapping[str, Any]], DefinitionDiagnostics]] = {
    DECLARATIVE_KIND: _validate_declarative,
    COMFYUI_KIND: validate_comfyui_definition,
}

_CURRENT_SCHEMA_VERSION_BY_KIND: Mapping[str, str] = {
    DECLARATIVE_KIND: CURRENT_SCHEMA_VERSION,
    COMFYUI_KIND: COMFYUI_SCHEMA_VERSION,
}


def current_schema_version(document: object) -> str:
    """一份定义所属版本线的当前版本。

    ``kind`` 认不出时退回声明式那条线：版本档位只是给导入确认看的提示，真正的闸门是校验器——
    它对名录外的 kind 已经直接拒绝，此处再编一个版本号出来没有意义。
    """
    kind = document.get("kind") if isinstance(document, Mapping) else None
    return _CURRENT_SCHEMA_VERSION_BY_KIND.get(str(kind), CURRENT_SCHEMA_VERSION)


@cache
def _container_validator() -> Draft202012Validator:
    schema = {
        "type": "object",
        "required": ["kind"],
        "properties": {"kind": {"enum": sorted(_KIND_VALIDATORS)}},
    }
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _container_issues(document: Any) -> Iterator[DefinitionIssue]:
    for error in _container_validator().iter_errors(document):
        yield from translate_schema_error(error, removed_fields={})


def _structural_issues(document: Any) -> Iterator[DefinitionIssue]:
    for error in _schema_validator().iter_errors(document):
        yield from translate_schema_error(most_specific(error), removed_fields=REMOVED_FIELD_REASONS)


class _Scope:
    """占位符的可见范围：所在节决定保留变量是否可用，locals 是 ``$each`` 引入的循环变量。"""

    __slots__ = ("locals", "section")

    def __init__(self, *, section: str, locals_: frozenset[str] = frozenset()) -> None:
        self.section = section
        self.locals = locals_

    def with_locals(self, names: set[str]) -> _Scope:
        return _Scope(section=self.section, locals_=self.locals | frozenset(names))


class _SemanticChecker:
    """在结构成立的定义上跑语义规则，逐条把违规记成诊断。"""

    def __init__(self, document: Mapping[str, Any]) -> None:
        self._document = document
        self._media_type = definition_media_type(document)
        self._rules = MEDIA_TYPE_RULES[self._media_type]
        self._inputs: Mapping[str, Any] = document.get("inputs") or {}
        self._auth: Mapping[str, Any] = document.get("auth") or {}
        self._list_inputs = {name for name, decl in self._inputs.items() if decl.get("source") in LIST_INPUT_SOURCES}
        self._referenced_inputs: set[str] = set()
        self.errors: list[DefinitionIssue] = []
        self.warnings: list[DefinitionIssue] = []

    def run(self) -> None:
        self._check_auth_section()
        for section in ("submit", "poll", "result"):
            if section in self._document:
                self._check_request(section)
        self._check_enum_maps()
        self._check_defaults()
        self._check_status_map()
        self._check_inputs_referenced()
        self._check_input_sources()
        self._check_artifact_extract()
        self._check_capabilities()

    def _error(self, path: str, code: DefinitionErrorCode, **params: Any) -> None:
        self.errors.append(DefinitionIssue(path, code, params))

    def _media_type_mismatch(self, path: str, name: str) -> DefinitionIssue:
        return DefinitionIssue(
            path,
            DefinitionErrorCode.MEDIA_TYPE_FIELD_NOT_ALLOWED,
            {"name": name, "media_type": self._media_type},
        )

    def _warn(self, path: str, code: DefinitionErrorCode, **params: Any) -> None:
        self.warnings.append(DefinitionIssue(path, code, params))

    def _check_auth_section(self) -> None:
        """auth 节的检查与 ComfyUI 定义同一份实现，只有变量作用域是本 kind 自己的。"""
        issues = check_auth_section(self._auth, variable_issues=self._auth_variable_issues)
        self.errors.extend(issues.errors)
        self.warnings.extend(issues.warnings)

    def _auth_variable_issues(self, path: str, name: str) -> list[DefinitionIssue]:
        """auth 节里 ``api_key`` 以外的变量：走与其余节同一条作用域判定。

        声明式定义的 auth 节允许引用 ``base_url`` 这类基础变量（凭证按供应商地址分发的形态），
        故这里不是「除 api_key 一律拒绝」，而是把整条作用域规则套在 auth 这个 section 上。
        """
        issue = self._variable_issue(name, path, _Scope(section="auth"))
        return [] if issue is None else [issue]

    def _check_request(self, section: str) -> None:
        request: Mapping[str, Any] = self._document[section]
        scope = _Scope(section=section)
        url = request.get("url")
        self._scan_template(url, join_path(section, "url"), scope)
        for name, template in (request.get("headers") or {}).items():
            self._scan_template(template, join_path(join_path(section, "headers"), name), scope)
        self._check_header_names(join_path(section, "headers"), request.get("headers") or {})
        if "body" in request:
            self._scan_node(request["body"], join_path(section, "body"), scope)
        self._check_auth_collisions(section, request, url)
        self._check_extract(section, request.get("extract") or {})
        if section == "poll" and "task_id" not in placeholder_names(json.dumps(request, ensure_ascii=False)):
            self._warn("poll", DefinitionErrorCode.POLL_WITHOUT_TASK_ID)

    def _check_header_names(self, path: str, headers: Mapping[str, Any]) -> None:
        self.errors.extend(duplicate_header_issues(path, headers))

    def _check_auth_collisions(self, section: str, request: Mapping[str, Any], url: object) -> None:
        auth_headers = {name.lower() for name in (self._auth.get("headers") or {})}
        for name in request.get("headers") or {}:
            if name.lower() in auth_headers:
                self._error(
                    join_path(join_path(section, "headers"), name),
                    DefinitionErrorCode.AUTH_HEADER_CONFLICT,
                    header=name,
                )
        auth_query = set(self._auth.get("query") or {})
        for name in sorted(_url_query_names(url) & auth_query):
            self._error(join_path(section, "url"), DefinitionErrorCode.AUTH_QUERY_CONFLICT, param=name)

    def _check_extract(self, section: str, extract: Mapping[str, Any]) -> None:
        base = join_path(section, "extract")
        for key, spec in extract.items():
            if key in _ALL_ARTIFACT_KEYS and key not in self._rules.artifact_keys:
                self.errors.append(self._media_type_mismatch(join_path(base, key), key))
            if key == "usage":
                if not self._rules.usage_extract:
                    self.errors.append(self._media_type_mismatch(join_path(base, key), key))
                for usage_key, usage_spec in spec.items():
                    self._check_extract_spec(usage_spec, join_path(join_path(base, "usage"), usage_key))
                continue
            self._check_extract_spec(spec, join_path(base, key))

    def _check_extract_spec(self, spec: object, path: str) -> None:
        items = spec.get("paths", []) if isinstance(spec, dict) else spec
        if not isinstance(items, list):
            return
        for index, item in enumerate(items):
            item_path = join_path(path, index)
            if not isinstance(item, dict):
                self._check_json_path(item, item_path)
                continue
            self._check_json_path(item.get("path"), item_path)
            for then_index, then_path in enumerate(item.get("then") or []):
                self._check_json_path(then_path, join_path(join_path(item_path, "then"), then_index))

    def _check_json_path(self, source: object, path: str) -> None:
        try:
            parsed = parse_json_path(source)
        except JsonPathSubsetError as exc:
            self._error(path, exc.code, path_expression=exc.source, position=exc.position)
            return
        if parsed.has_wildcard:
            self._warn(path, DefinitionErrorCode.JSONPATH_WILDCARD_ORDER, path_expression=parsed.source)

    def _scan_node(self, node: object, path: str, scope: _Scope, *, in_array: bool = False) -> None:
        if isinstance(node, str):
            self._scan_template(node, path, scope)
            return
        if isinstance(node, list):
            for index, item in enumerate(node):
                self._scan_node(item, join_path(path, index), scope, in_array=True)
            return
        if not isinstance(node, dict):
            return
        for key, value in node.items():
            if key == "$when":
                if value not in self._inputs:
                    self._error(join_path(path, key), DefinitionErrorCode.WHEN_UNKNOWN_INPUT, name=str(value))
                elif scope.section != "submit":
                    self._error(join_path(path, key), DefinitionErrorCode.INPUT_OUT_OF_SCOPE, name=str(value))
                continue
            if key == "$each":
                self._scan_each(value, join_path(path, key), scope, in_array=in_array)
                continue
            self._scan_node(value, join_path(path, key), scope)

    def _scan_each(self, directive: Mapping[str, Any], path: str, scope: _Scope, *, in_array: bool) -> None:
        if in_array != ("item" in directive):
            self._error(path, DefinitionErrorCode.EACH_POSITION_MISMATCH)
        if directive.get("as") == "index":
            self._error(join_path(path, "as"), DefinitionErrorCode.EACH_ALIAS_RESERVED, name="index")
        name = str(directive.get("in", "")).removeprefix("inputs.")
        if name not in self._list_inputs:
            self._error(join_path(path, "in"), DefinitionErrorCode.EACH_IN_NOT_LIST_INPUT, name=name)
        elif scope.section != "submit":
            self._error(join_path(path, "in"), DefinitionErrorCode.INPUT_OUT_OF_SCOPE, name=name)
        else:
            self._referenced_inputs.add(name)
        inner = scope.with_locals({str(directive.get("as")), "index"})
        for key in ("item", "key", "value"):
            if key in directive:
                self._scan_node(directive[key], join_path(path, key), inner)

    def _scan_template(self, template: object, path: str, scope: _Scope) -> None:
        if not isinstance(template, str):
            return
        for fragment in malformed_placeholders(template):
            self._error(path, DefinitionErrorCode.MALFORMED_PLACEHOLDER, fragment=fragment)
        for name in placeholder_names(template):
            self._check_variable(name, path, scope)

    def _check_variable(self, name: str, path: str, scope: _Scope) -> None:
        issue = self._variable_issue(name, path, scope)
        if issue is not None:
            self.errors.append(issue)

    def _variable_issue(self, name: str, path: str, scope: _Scope) -> DefinitionIssue | None:
        """一处占位符引用是否越界，越界即给出那一条诊断。

        产出诊断而非就地记账：auth 节的检查由两种 kind 共用的实现驱动，它要拿到诊断本身才能
        按严重度归列。
        """
        if name == "api_key":
            return None if scope.section == "auth" else DefinitionIssue(path, DefinitionErrorCode.API_KEY_OUTSIDE_AUTH)
        if name == "task_id":
            if scope.section in {"poll", "result"}:
                return None
            return DefinitionIssue(path, DefinitionErrorCode.TASK_ID_OUT_OF_SCOPE)
        if name == "result_id":
            return self._result_id_issue(path, scope)
        if name in scope.locals or name in self._rules.variables:
            return None
        if name.startswith("inputs."):
            return self._input_reference_issue(name.removeprefix("inputs."), path, scope)
        if name in _ALL_VARIABLES:
            return self._media_type_mismatch(path, name)
        return DefinitionIssue(path, DefinitionErrorCode.UNDECLARED_VARIABLE, {"name": name})

    def _result_id_issue(self, path: str, scope: _Scope) -> DefinitionIssue | None:
        if scope.section != "result":
            return DefinitionIssue(path, DefinitionErrorCode.RESULT_ID_OUT_OF_SCOPE)
        poll_extract = (self._document.get("poll") or {}).get("extract") or {}
        if "result_id" not in poll_extract:
            return DefinitionIssue(path, DefinitionErrorCode.RESULT_ID_WITHOUT_EXTRACT)
        return None

    def _input_reference_issue(self, name: str, path: str, scope: _Scope) -> DefinitionIssue | None:
        if name not in self._inputs:
            return DefinitionIssue(path, DefinitionErrorCode.UNDECLARED_VARIABLE, {"name": f"inputs.{name}"})
        if scope.section != "submit":
            return DefinitionIssue(path, DefinitionErrorCode.INPUT_OUT_OF_SCOPE, {"name": name})
        if name in self._list_inputs:
            return DefinitionIssue(path, DefinitionErrorCode.LIST_INPUT_REQUIRES_EACH, {"name": name})
        self._referenced_inputs.add(name)
        return None

    def _check_enum_maps(self) -> None:
        allowed = self._rules.enum_map_variables
        for name in self._document.get("enum_maps") or {}:
            if name in allowed:
                continue
            path = join_path("enum_maps", name)
            if name in _ALL_ENUM_MAP_VARIABLES:
                self.errors.append(self._media_type_mismatch(path, name))
                continue
            self._error(
                path,
                DefinitionErrorCode.ENUM_MAP_VARIABLE_NOT_ALLOWED,
                variable=name,
                allowed=" / ".join(sorted(allowed)),
            )

    def _check_defaults(self) -> None:
        enum_maps: Mapping[str, Mapping[str, Any]] = self._document.get("enum_maps") or {}
        value_types = self._rules.default_value_types
        for name, value in (self._document.get("defaults") or {}).items():
            if name not in value_types:
                path = join_path("defaults", name)
                if name in _ALL_DEFAULTABLE_VARIABLES:
                    self.errors.append(self._media_type_mismatch(path, name))
                    continue
                self._error(
                    path,
                    DefinitionErrorCode.DEFAULT_VARIABLE_NOT_ALLOWED,
                    variable=name,
                    allowed=" / ".join(sorted(value_types)),
                )
                continue
            expected = value_types[name]
            if not isinstance(value, expected) or (isinstance(value, bool) and expected is not bool):
                self._error(
                    join_path("defaults", name),
                    DefinitionErrorCode.DEFAULT_VALUE_TYPE_INVALID,
                    variable=name,
                    expected=expected.__name__,
                )
                continue
            mapping = enum_maps.get(name)
            if mapping is not None and enum_map_key(value) not in mapping:
                self._error(
                    join_path("defaults", name),
                    DefinitionErrorCode.DEFAULT_VALUE_NOT_IN_ENUM_MAP,
                    variable=name,
                    value=str(value),
                    allowed=" / ".join(sorted(mapping)),
                )

    def _check_status_map(self) -> None:
        for raw, target in (self._document.get("status_map") or {}).items():
            if target in CANONICAL_STATUSES:
                continue
            self._error(
                join_path("status_map", raw),
                DefinitionErrorCode.STATUS_MAP_TARGET_INVALID,
                target=str(target),
                allowed=" / ".join(sorted(CANONICAL_STATUSES)),
            )

    def _check_inputs_referenced(self) -> None:
        for name in self._inputs:
            if name not in self._referenced_inputs:
                self._error(join_path("inputs", name), DefinitionErrorCode.INPUT_NOT_REFERENCED)

    def _check_input_sources(self) -> None:
        for name, declaration in self._inputs.items():
            source = str(declaration.get("source"))
            if source not in self._rules.input_sources:
                self.errors.append(self._media_type_mismatch(join_path(join_path("inputs", name), "source"), source))
            encoding = str(declaration.get("encoding"))
            if encoding == "url" and source not in IMAGE_INPUT_SOURCES:
                self._error(
                    join_path(join_path("inputs", name), "encoding"),
                    DefinitionErrorCode.INPUT_ENCODING_NOT_ALLOWED,
                    encoding=encoding,
                    source=source,
                )

    def _check_artifact_extract(self) -> None:
        """产物所在节至少写一项本媒体类型的产物提取键。

        视频定义的这条规则由 ``schema.json`` 在结构层兜住，这里对视频不会再命中。
        """
        section = "result" if "result" in self._document else "poll"
        extract: Mapping[str, Any] = self._document[section].get("extract") or {}
        if not any(key in extract for key in self._rules.artifact_keys):
            self._error(
                join_path(section, "extract"),
                DefinitionErrorCode.ARTIFACT_EXTRACT_MISSING,
                keys=" / ".join(self._rules.artifact_keys),
            )

    def _check_capabilities(self) -> None:
        capabilities: Mapping[str, Any] = self._document.get("capabilities") or {}
        for name in capabilities:
            if name not in self._rules.capabilities:
                self.errors.append(self._media_type_mismatch(join_path("capabilities", name), name))
        required = self._rules.required_capabilities
        if required and not any(capabilities.get(name) is True for name in required):
            self._error(
                "capabilities",
                DefinitionErrorCode.CAPABILITY_NOT_DECLARED,
                allowed=" / ".join(required),
            )
        if self._media_type == "video":
            self._check_video_capabilities(capabilities)
        else:
            self._check_image_capabilities(capabilities)

    def _used_sources(self) -> set[object]:
        return {decl.get("source") for name, decl in self._inputs.items() if name in self._referenced_inputs}

    def _check_image_capabilities(self, capabilities: Mapping[str, Any]) -> None:
        """图片能力显式声明，不从输入推导；声明与请求形状、参考图上限三者须互相一致。"""
        image_to_image = capabilities.get("image_to_image") is True
        path = "capabilities.image_to_image"
        uses_reference_images = "reference_images" in self._used_sources()
        if image_to_image and not uses_reference_images:
            self._error(
                path,
                DefinitionErrorCode.CAPABILITY_DECLARED_WITHOUT_INPUT,
                capability="image_to_image",
                source="reference_images",
            )
        elif not image_to_image and uses_reference_images:
            self._error(
                path,
                DefinitionErrorCode.CAPABILITY_INPUT_WITHOUT_DECLARATION,
                capability="image_to_image",
                source="reference_images",
            )

        has_limit = _capability_is_on("max_reference_images", capabilities.get("max_reference_images"))
        if image_to_image and not has_limit:
            self._error(
                path,
                DefinitionErrorCode.CAPABILITY_INCOHERENT,
                capability="image_to_image",
                requirement="max_reference_images > 0",
            )
        elif has_limit and not image_to_image:
            self._error(
                "capabilities.max_reference_images",
                DefinitionErrorCode.CAPABILITY_INCOHERENT,
                capability="max_reference_images",
                requirement="image_to_image = true",
            )

        if capabilities.get("text_to_image") is True and requires_image_input(self._inputs):
            self._error(
                "capabilities.text_to_image",
                DefinitionErrorCode.CAPABILITY_INCOHERENT,
                capability="text_to_image",
                requirement="inputs.*.required = false",
            )

    def _check_video_capabilities(self, capabilities: Mapping[str, Any]) -> None:
        used_sources = self._used_sources()
        for capability, source in VIDEO_INPUT_SLOTS.values():
            declared = _capability_is_on(capability, capabilities.get(capability))
            path = join_path("capabilities", capability)
            if declared and source not in used_sources:
                self._error(
                    path,
                    DefinitionErrorCode.CAPABILITY_DECLARED_WITHOUT_INPUT,
                    capability=capability,
                    source=source,
                )
            elif not declared and source in used_sources:
                self._error(
                    path,
                    DefinitionErrorCode.CAPABILITY_INPUT_WITHOUT_DECLARATION,
                    capability=capability,
                    source=source,
                )

        for i, group in enumerate(capabilities.get("exclusive_inputs", [])):
            for j, slot in enumerate(group):
                capability, _ = VIDEO_INPUT_SLOTS[slot]
                if not _capability_is_on(capability, capabilities.get(capability)):
                    self._error(
                        f"capabilities.exclusive_inputs[{i}][{j}]",
                        DefinitionErrorCode.CAPABILITY_INCOHERENT,
                        capability="exclusive_inputs",
                        requirement=capability,
                    )

        mode = capabilities.get("reference_audio_mode", ReferenceAudioMode.NONE.value)
        count = capabilities.get("max_reference_audio_count", 0)
        if not audio_capability_pair_is_coherent(mode=mode, count=count):
            self._error(
                "capabilities.reference_audio_mode",
                DefinitionErrorCode.CAPABILITY_INCOHERENT,
                capability="reference_audio_mode",
                requirement="max_reference_audio_count > 0",
            )
        if capabilities.get("reference_audio_per_image") is True and mode != ReferenceAudioMode.DIRECT.value:
            self._error(
                "capabilities.reference_audio_per_image",
                DefinitionErrorCode.CAPABILITY_INCOHERENT,
                capability="reference_audio_per_image",
                requirement="reference_audio_mode = direct",
            )
        if capabilities.get("first_frame_ratio_adaptive_only") is True and capabilities.get("first_frame") is not True:
            self._error(
                "capabilities.first_frame_ratio_adaptive_only",
                DefinitionErrorCode.CAPABILITY_INCOHERENT,
                capability="first_frame_ratio_adaptive_only",
                requirement="first_frame = true",
            )

        declared_t2v = capabilities.get("text_to_video")
        if isinstance(declared_t2v, bool):
            requires_image = requires_image_input(self._inputs)
            if declared_t2v is requires_image:
                self._error(
                    "capabilities.text_to_video",
                    DefinitionErrorCode.CAPABILITY_INCOHERENT,
                    capability="text_to_video",
                    requirement=f"text_to_video = {str(not requires_image).lower()}",
                )


def _capability_is_on(capability: str, value: object) -> bool:
    if capability == "max_reference_images":
        return isinstance(value, int | float) and not isinstance(value, bool) and value == int(value) and value > 0
    if capability == "reference_audio_mode":
        return value is not None and value != "none"
    return value is True


def _url_query_names(url: object) -> set[str]:
    if not isinstance(url, str) or "?" not in url:
        return set()
    query = url.split("?", 1)[1].split("#", 1)[0]
    return {name for name, _ in parse_qsl(query, keep_blank_values=True)}
