"""赞助商预设：设置页一键预填的自定义供应商入口，不登记模型清单。

预设只在三处生效：设置页按接口地址的主机名认出对应的自定义供应商并显示赞助商卡片；新建时预填名称、接口地址与
模型发现协议；模型发现与添加模型时按预设修正调用端点并给出路径覆盖（ADR 0014）。供应商与模型照常保存为普通的
自定义供应商行，路径覆盖随模型行落库，所以预设下线只需删掉这里的条目，已保存的供应商照常可用。
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from urllib.parse import urlsplit


@dataclass(frozen=True)
class DiscoveryEndpointRule:
    """改写一个按名字推出的调用端点：推出的是 ``source``、且模型名匹配 ``model_pattern`` 时改为 ``target``。

    ``model_pattern`` 从模型名开头匹配；模型名取最后一个 ``/`` 之后的部分并转小写。不给时同一 ``source`` 一律改写。
    """

    source: str
    target: str
    model_pattern: re.Pattern[str] | None = None

    def applies(self, model_name: str, endpoint: str) -> bool:
        return endpoint == self.source and (
            self.model_pattern is None or self.model_pattern.match(model_name) is not None
        )


@dataclass(frozen=True)
class SponsorPreset:
    """一个赞助商的自定义供应商预设。

    ``base_url`` 是新建时预填的接口地址，也是认出已保存供应商的依据（只比主机名）。``discovery_endpoint_rules``
    按顺序取第一条命中的改写；``endpoint_path_overrides`` 按调用端点给出该端点的路径覆盖。
    """

    id: str
    display_name: str
    icon_key: str
    url: str
    base_url: str
    discovery_format: str
    tagline_key: str
    benefit_key: str
    order: int = 0
    # 发现请求实际打到的基础地址；预设的 base_url 因路径覆盖必须是裸域名、
    # 而模型列表挂在子路径下时给出（如 metaso 的 /api/minimax/v1）。为空时沿用 base_url。
    discovery_base_url: str = ""
    discovery_endpoint_rules: tuple[DiscoveryEndpointRule, ...] = ()
    endpoint_path_overrides: Mapping[str, Mapping[str, str]] = field(default_factory=dict)

    def discovered_endpoint(self, model_id: str, endpoint: str) -> str:
        """按预设改写后的调用端点；没有命中的规则时原样返回。"""
        name = model_id.strip().lower().rsplit("/", 1)[-1]
        return next((rule.target for rule in self.discovery_endpoint_rules if rule.applies(name, endpoint)), endpoint)

    def path_overrides_for(self, endpoint: str) -> dict[str, str] | None:
        """该调用端点的路径覆盖；预设没有为它给出覆盖时为 ``None``。"""
        overrides = self.endpoint_path_overrides.get(endpoint)
        return dict(overrides) if overrides else None

    def path_overrides_by_endpoint(self) -> dict[str, dict[str, str]]:
        return {endpoint: dict(overrides) for endpoint, overrides in self.endpoint_path_overrides.items()}


# ModelGo 的 Seedream 4.0 与 5.0 系列共用 OpenAI 图片路径，不走方舟 /api/v3；两个 Seedream 端点共用同一份请求声明，一并覆盖。
_MODELGO_SEEDREAM_PATHS = MappingProxyType({"generate": "/v1/images/generations"})

SPONSOR_PRESETS: Mapping[str, SponsorPreset] = MappingProxyType(
    {
        "modelgo": SponsorPreset(
            id="modelgo",
            display_name="ModelGo",
            icon_key="modelgo",
            url=(
                "https://modelgo.ai/?utm_source=arcreel&utm_medium=sponsorship"
                "&utm_content=app&campaign_id=arcreel&ad_group_id=app"
            ),
            base_url="https://api.modelgo.ai",
            discovery_format="openai",
            tagline_key="provider_sponsor_modelgo_tagline",
            benefit_key="provider_sponsor_modelgo_benefit",
            discovery_endpoint_rules=(
                # Gemini 文本经 OpenAI Chat 提供；Gemini 图片仍走原生 generateContent。
                DiscoveryEndpointRule("gemini-generate", "openai-chat"),
                DiscoveryEndpointRule("openai-chat", "anthropic-messages", re.compile(r"claude-")),
                # GPT 文本走 Responses；仅 Chat Completions 提供的音频、实时、转写与搜索变体保持 Chat。
                DiscoveryEndpointRule(
                    "openai-chat", "openai-responses", re.compile(r"gpt-(?!.*(?:audio|realtime|transcribe|search))")
                ),
            ),
            endpoint_path_overrides=MappingProxyType(
                {
                    "ark-seedream-3": _MODELGO_SEEDREAM_PATHS,
                    "ark-seedream-4": _MODELGO_SEEDREAM_PATHS,
                    # MiniMax 视频挂在 /minimax 下，查询直接在提交路径后追加任务 ID，不含原厂的 /query 段。
                    "minimax-h3": MappingProxyType(
                        {
                            "submit": "/minimax/v2/video_generation",
                            "poll": "/minimax/v2/video_generation/{{ task_id }}",
                        }
                    ),
                }
            ),
        ),
        # 秘塔科技：视频生成走与 MiniMax 官方同构的 H3 v2 协议，但全部挂在其自有域名的
        # /api/minimax 子路径下；base_url 必须保持裸域名（路径覆盖按原样 base_url 拼接），
        # 模型发现因此在 discovery_base_url 单列。seedance-* 与 happywan 名字推断会落到方舟 /
        # 百炼端点，统一改写到 minimax-h3（与官方 H3 端点共用同一份声明式请求）。
        "metaso": SponsorPreset(
            id="metaso",
            display_name="秘塔科技",
            icon_key="metaso",
            url="https://metaso.cn/minimax-h3/?s=arc",
            base_url="https://metaso.cn",
            discovery_format="openai",
            discovery_base_url="https://metaso.cn/api/minimax/v1",
            tagline_key="provider_sponsor_metaso_tagline",
            benefit_key="provider_sponsor_metaso_benefit",
            order=1,
            discovery_endpoint_rules=(
                DiscoveryEndpointRule("ark-seedance-1", "minimax-h3", re.compile(r"seedance-")),
                DiscoveryEndpointRule("ark-seedance-2", "minimax-h3", re.compile(r"seedance-")),
                DiscoveryEndpointRule("ark-seedance-2-5", "minimax-h3", re.compile(r"seedance-")),
                DiscoveryEndpointRule("dashscope-happywan-video", "minimax-h3"),
            ),
            endpoint_path_overrides=MappingProxyType(
                {
                    "minimax-h3": MappingProxyType(
                        {
                            "submit": "/api/minimax/v2/video_generation",
                            "poll": "/api/minimax/v2/query/video_generation/{{ task_id }}",
                        }
                    ),
                }
            ),
        ),
    }
)


def sponsor_presets() -> tuple[SponsorPreset, ...]:
    """在架的赞助商预设，按展示顺序。"""
    return tuple(sorted(SPONSOR_PRESETS.values(), key=lambda preset: (preset.order, preset.id)))


def _hostname(url: str | None) -> str | None:
    text = (url or "").strip()
    if not text:
        return None
    try:
        host = urlsplit(text if "://" in text else f"//{text}").hostname or ""
    except ValueError:
        return None
    return host.rstrip(".") or None


def match_sponsor_preset_by_base_url(base_url: str | None) -> SponsorPreset | None:
    """接口地址对应的赞助商预设：主机名（不分大小写）与预设的接口地址相同即对应，不看协议、端口与路径。"""
    host = _hostname(base_url)
    if host is None:
        return None
    return next((preset for preset in sponsor_presets() if _hostname(preset.base_url) == host), None)


def effective_discovery_base_url(base_url: str | None) -> str | None:
    """模型发现与连通性探针实际使用的基础地址：预设给出 ``discovery_base_url`` 时按它发出。

    预设的 base_url 保持裸域名供路径覆盖拼接，而模型列表挂在子路径下的供应商（如 metaso）
    需要单列发现地址；未匹配预设或预设未单列时原样返回。
    """
    preset = match_sponsor_preset_by_base_url(base_url)
    if preset is not None and preset.discovery_base_url:
        return preset.discovery_base_url
    return base_url
