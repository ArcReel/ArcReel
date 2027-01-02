"""失败文案里的供应商、模型与条目显示名。

失败的 ``params`` 存机器值（供应商 ID、上游模型 ID、条目引用），Agent 与前端都按它们定位；渲染成文时才把
约定参数名的值换成创作者认得的名称。替换规则只有 :meth:`DisplayNames.apply` 这一份，所有失败
渲染函数都把目录作为必填参数传到这里。
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from lib.backends.providers import AGENT_PROVIDER_PREFIX as AGENT_PROVIDER_PREFIX
from lib.backends.providers import agent_provider_id as agent_provider_id
from lib.backends.providers import is_agent_provider as is_agent_provider
from lib.backends.providers import parse_agent_provider_id as parse_agent_provider_id

PROVIDER_PARAMS = ("provider", "provider_id", "claimed_provider_id", "actual_provider_id")
MODEL_PARAM = "model"
SUCCESSOR_PARAM = "successor"


@dataclass(frozen=True)
class DisplayNames:
    """一次请求内按请求语言成文的供应商名、模型名与条目名。

    ``providers`` 以供应商 ID 为键；``models`` 以 ``(供应商 ID, 模型 ID)`` 为键；``entries`` 以条目引用为键，
    只收显示名唯一的引用（两栖条目各媒体类型的显示名不同时不收）。
    ``deleted_provider`` 是目录里查不到的供应商的泛称；``deleted_agent_provider`` 是查不到的
    智能体接入（``agent-<接入 id>``，接入已删除）的泛称，未提供时与 ``deleted_provider`` 相同。
    """

    providers: Mapping[str, str]
    models: Mapping[tuple[str, str], str]
    deleted_provider: str
    deleted_agent_provider: str | None = None
    entries: Mapping[str, str] = field(default_factory=dict)
    _models_by_id: Mapping[str, str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.providers, MappingProxyType):
            object.__setattr__(self, "providers", MappingProxyType(dict(self.providers)))
        if not isinstance(self.models, MappingProxyType):
            object.__setattr__(self, "models", MappingProxyType(dict(self.models)))
        if not isinstance(self.entries, MappingProxyType):
            object.__setattr__(self, "entries", MappingProxyType(dict(self.entries)))
        candidates: dict[str, set[str]] = {}
        for (_, model_id), name in self.models.items():
            candidates.setdefault(model_id, set()).add(name)
        unique = {model_id: next(iter(names)) for model_id, names in candidates.items() if len(names) == 1}
        object.__setattr__(self, "_models_by_id", MappingProxyType(unique))

    def provider(self, provider_id: str) -> str:
        """供应商名；目录里查不到时返回「已删除的供应商」，智能体接入返回「已删除的智能体接入」。"""
        name = self.providers.get(provider_id)
        if name is not None:
            return name
        if self.deleted_agent_provider is not None and is_agent_provider(provider_id):
            return self.deleted_agent_provider
        return self.deleted_provider

    def model(self, model_id: str, *, provider_id: str | None = None) -> str:
        """模型名；目录里查不到时返回模型 ID。"""
        if provider_id is not None:
            return self.models.get((provider_id, model_id), model_id)
        return self._models_by_id.get(model_id, model_id)

    def entry(self, ref: str) -> str:
        """条目显示名；目录里查不到、或同一引用有多个显示名时返回条目引用。"""
        return self.entries.get(ref, ref)

    def apply(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """返回把约定参数名的 ID 换成显示名后的参数副本，其余参数原样保留。"""
        applied = dict(params)
        owner = next((value for key in ("provider", "provider_id") if isinstance(value := params.get(key), str)), None)
        for key in PROVIDER_PARAMS:
            value = params.get(key)
            if isinstance(value, str):
                applied[key] = self.provider(value)
        model = params.get(MODEL_PARAM)
        if isinstance(model, str):
            applied[MODEL_PARAM] = self.model(model, provider_id=owner)
        successor = params.get(SUCCESSOR_PARAM)
        if isinstance(successor, str):
            applied[SUCCESSOR_PARAM] = self.entry(successor)
        return applied
