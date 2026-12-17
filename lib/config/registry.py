from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

from arcreel_catalog_core import AGENT_WIRE_PROTOCOLS
from lib.backends.agnes_shared import AGNES_BASE_URL
from lib.backends.ark_shared import ARK_BASE_URL
from lib.backends.dashscope_shared import DASHSCOPE_BASE_URL
from lib.backends.gemini_shared import OFFICIAL_GOOGLE_AISTUDIO_BASE_URL
from lib.backends.minimax_shared import MINIMAX_BASE_URL, MINIMAX_INTL_BASE_URL
from lib.config.url_utils import OFFICIAL_ANTHROPIC_BASE_URL, OFFICIAL_OPENAI_BASE_URL

BillingMode = Literal["metered", "subscription"]
VALID_BILLING_MODES: frozenset[str] = frozenset({"metered", "subscription"})

_VALID_LANES = frozenset({"image", "video", "audio"})
_VALID_AGENT_PROTOCOLS = frozenset(AGENT_WIRE_PROTOCOLS)

MODELGO_ROOT = "https://api.modelgo.ai"
MODELGO_OPENAI_BASE_URL = f"{MODELGO_ROOT}/v1"
DASHSCOPE_INTL_BASE_URL = "https://dashscope-intl.aliyuncs.com"
ARK_AGENT_PLAN_OPENAI_BASE_URL = "https://ark.cn-beijing.volces.com/api/plan/v3"
ARK_AGENT_PLAN_ANTHROPIC_BASE_URL = "https://ark.cn-beijing.volces.com/api/plan"
ARK_CODING_PLAN_OPENAI_BASE_URL = "https://ark.cn-beijing.volces.com/api/coding/v3"
ARK_CODING_PLAN_ANTHROPIC_BASE_URL = "https://ark.cn-beijing.volces.com/api/coding"
DEEPSEEK_OPENAI_BASE_URL = "https://api.deepseek.com/v1"
DEEPSEEK_ANTHROPIC_BASE_URL = "https://api.deepseek.com/anthropic"
ZHIPU_CN_OPENAI_BASE_URL = "https://open.bigmodel.cn/api/paas/v4"
ZHIPU_CN_ANTHROPIC_BASE_URL = "https://open.bigmodel.cn/api/anthropic"
ZHIPU_GLOBAL_OPENAI_BASE_URL = "https://api.z.ai/api/paas/v4"
ZHIPU_GLOBAL_ANTHROPIC_BASE_URL = "https://api.z.ai/api/anthropic"
ZHIPU_CODING_CN_OPENAI_BASE_URL = "https://open.bigmodel.cn/api/coding/paas/v4"
ZHIPU_CODING_GLOBAL_OPENAI_BASE_URL = "https://api.z.ai/api/coding/paas/v4"
MOONSHOT_CN_OPENAI_BASE_URL = "https://api.moonshot.cn/v1"
MOONSHOT_CN_ANTHROPIC_BASE_URL = "https://api.moonshot.cn/anthropic"
MOONSHOT_GLOBAL_OPENAI_BASE_URL = "https://api.moonshot.ai/v1"
MOONSHOT_GLOBAL_ANTHROPIC_BASE_URL = "https://api.moonshot.ai/anthropic"
KIMI_CODE_CN_ANTHROPIC_BASE_URL = "https://api.kimi.com/coding"
KIMI_CODE_CN_OPENAI_BASE_URL = "https://api.kimi.com/coding/v1"
KIMI_CODE_GLOBAL_ANTHROPIC_BASE_URL = "https://api.kimi.ai/coding"
KIMI_CODE_GLOBAL_OPENAI_BASE_URL = "https://api.kimi.ai/coding/v1"
MINIMAX_CN_ANTHROPIC_BASE_URL = "https://api.minimaxi.com/anthropic"
MINIMAX_GLOBAL_ANTHROPIC_BASE_URL = "https://api.minimax.io/anthropic"
XIAOMI_OPENAI_BASE_URL = "https://api.xiaomimimo.com/v1"
XIAOMI_ANTHROPIC_BASE_URL = "https://api.xiaomimimo.com/anthropic"
XIAOMI_TOKEN_CN_OPENAI_BASE_URL = "https://token-plan-cn.xiaomimimo.com/v1"
XIAOMI_TOKEN_CN_ANTHROPIC_BASE_URL = "https://token-plan-cn.xiaomimimo.com/anthropic"
XIAOMI_TOKEN_SGP_OPENAI_BASE_URL = "https://token-plan-sgp.xiaomimimo.com/v1"
XIAOMI_TOKEN_SGP_ANTHROPIC_BASE_URL = "https://token-plan-sgp.xiaomimimo.com/anthropic"
XIAOMI_TOKEN_AMS_OPENAI_BASE_URL = "https://token-plan-ams.xiaomimimo.com/v1"
XIAOMI_TOKEN_AMS_ANTHROPIC_BASE_URL = "https://token-plan-ams.xiaomimimo.com/anthropic"
XAI_OPENAI_BASE_URL = "https://api.x.ai/v1"


@dataclass(frozen=True)
class SitePreset:
    """内置供应商通道的区域站点预设（代码维护，不从同步目录 JSON 注入）。"""

    id: str
    label_key: str
    base_url: str
    protocol_base_urls: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        unknown = set(self.protocol_base_urls) - _VALID_AGENT_PROTOCOLS
        if unknown:
            raise ValueError(f"SitePreset {self.id!r} protocol_base_urls 含未知协议 {sorted(unknown)}")


@dataclass(frozen=True)
class VendorMeta:
    """内置厂商分组元数据：用于将同一厂商下的多个扁平通道（provider_id）折叠为单厂商条目。"""

    id: str
    display_name: str
    icon_key: str


VENDOR_REGISTRY: dict[str, VendorMeta] = {
    "google": VendorMeta(id="google", display_name="Google", icon_key="gemini"),
    "ark": VendorMeta(id="ark", display_name="火山方舟", icon_key="volcengine"),
    "grok": VendorMeta(id="grok", display_name="Grok", icon_key="grok"),
    "openai": VendorMeta(id="openai", display_name="OpenAI", icon_key="openai"),
    "anthropic": VendorMeta(id="anthropic", display_name="Anthropic", icon_key="anthropic"),
    "deepseek": VendorMeta(id="deepseek", display_name="DeepSeek", icon_key="deepseek"),
    "vidu": VendorMeta(id="vidu", display_name="Vidu", icon_key="vidu"),
    "dashscope": VendorMeta(id="dashscope", display_name="阿里百炼", icon_key="bailian"),
    "minimax": VendorMeta(id="minimax", display_name="MiniMax", icon_key="minimax"),
    "zhipu": VendorMeta(id="zhipu", display_name="智谱 GLM", icon_key="zhipu"),
    "moonshot": VendorMeta(id="moonshot", display_name="Moonshot / Kimi", icon_key="kimi"),
    "xiaomi": VendorMeta(id="xiaomi", display_name="小米 MiMo", icon_key="xiaomi"),
    "kling": VendorMeta(id="kling", display_name="可灵 Kling", icon_key="kling"),
    "modelgo": VendorMeta(id="modelgo", display_name="ModelGo", icon_key="modelgo"),
    "agnes": VendorMeta(id="agnes", display_name="Agnes", icon_key="agnes"),
}


@dataclass(frozen=True)
class SponsorMeta:
    url: str
    order: int = 0
    tagline_key: str | None = None
    benefit_key: str | None = None


@dataclass(frozen=True)
class ProviderMeta:
    """一个内置供应商通道的代码事实：显示名、厂商分组、方案标签、凭证形态、默认地址、多协议地址包与出厂并发。

    供应商的模型清单、默认模型、模型能力与价格不在这里，经目录查询（``lib.catalog.query``）读取。
    """

    display_name: str
    required_keys: list[str]
    optional_keys: list[str] = field(default_factory=list)
    secret_keys: list[str] = field(default_factory=list)
    default_base_url: str | None = None
    credential_groups: list[list[str]] = field(default_factory=list)
    default_concurrency: dict[str, int] = field(default_factory=dict)
    vendor_id: str = ""
    sponsor: SponsorMeta | None = None
    plan_label_key: str | None = None
    default_billing_mode: BillingMode = "metered"
    site_presets: tuple[SitePreset, ...] = ()
    plan_risk_hint: bool = False
    agent_protocols: tuple[str, ...] = ()
    default_agent_protocol: str | None = None
    protocol_base_urls: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.vendor_id and self.vendor_id not in VENDOR_REGISTRY:
            raise ValueError(f"{self.display_name} vendor_id {self.vendor_id!r} 未登记在 VENDOR_REGISTRY 中")
        if self.default_billing_mode not in VALID_BILLING_MODES:
            raise ValueError(f"{self.display_name} default_billing_mode 非法: {self.default_billing_mode!r}")
        for lane, limit in self.default_concurrency.items():
            if lane not in _VALID_LANES:
                raise ValueError(
                    f"{self.display_name} default_concurrency 含未知 lane {lane!r}，合法值：{sorted(_VALID_LANES)}"
                )
            if type(limit) is not int or limit < 1:
                raise ValueError(f"{self.display_name} default_concurrency[{lane!r}] 必须是 >=1 的整数，得到 {limit!r}")
        unknown_agent = set(self.agent_protocols) - _VALID_AGENT_PROTOCOLS
        if unknown_agent:
            raise ValueError(f"{self.display_name} agent_protocols 含未知协议 {sorted(unknown_agent)}")
        if self.default_agent_protocol is not None:
            if self.default_agent_protocol not in _VALID_AGENT_PROTOCOLS:
                raise ValueError(f"{self.display_name} default_agent_protocol 非法: {self.default_agent_protocol!r}")
            if self.default_agent_protocol not in self.agent_protocols:
                raise ValueError(
                    f"{self.display_name} default_agent_protocol={self.default_agent_protocol!r} "
                    f"不在 agent_protocols={self.agent_protocols!r} 中"
                )
        unknown_urls = set(self.protocol_base_urls) - _VALID_AGENT_PROTOCOLS
        if unknown_urls:
            raise ValueError(f"{self.display_name} protocol_base_urls 含未知协议 {sorted(unknown_urls)}")
        if self.credential_groups:
            allowed = set(self.required_keys) & set(self.secret_keys)
            covered: set[str] = set()
            for group in self.credential_groups:
                if not group:
                    raise ValueError(f"{self.display_name} credential_groups 含空分组")
                unknown = set(group) - allowed
                if unknown:
                    raise ValueError(
                        f"{self.display_name} credential_groups 含未登记为 required∩secret 的 key {sorted(unknown)}"
                    )
                covered |= set(group)
            if covered != allowed:
                raise ValueError(f"{self.display_name} credential_groups 未覆盖 {sorted(allowed - covered)}")

    def fully_covered_credential_groups(self, values: Mapping[str, str | None]) -> list[list[str]]:
        """返回被 ``values`` 完整覆盖的凭证组（组内所有 key 均非空）。

        驱动凭证创建/更新端点的切组判定：未声明 credential_groups 的 provider
        （绝大多数）该列表恒为空，调用方据此保持"不做切组处理"的原语义不变。
        """
        return [group for group in self.credential_groups if all(values.get(k) for k in group)]


_MINIMAX_SITE_PRESETS: tuple[SitePreset, ...] = (
    SitePreset(
        id="cn",
        label_key="provider_site_cn",
        base_url=MINIMAX_BASE_URL,
        protocol_base_urls={
            "openai_chat": MINIMAX_BASE_URL,
            "anthropic": MINIMAX_CN_ANTHROPIC_BASE_URL,
        },
    ),
    SitePreset(
        id="global",
        label_key="provider_site_global",
        base_url=MINIMAX_INTL_BASE_URL,
        protocol_base_urls={
            "openai_chat": MINIMAX_INTL_BASE_URL,
            "anthropic": MINIMAX_GLOBAL_ANTHROPIC_BASE_URL,
        },
    ),
)

_ZHIPU_SITE_PRESETS: tuple[SitePreset, ...] = (
    SitePreset(
        id="cn",
        label_key="provider_site_cn",
        base_url=ZHIPU_CN_OPENAI_BASE_URL,
        protocol_base_urls={
            "openai_chat": ZHIPU_CN_OPENAI_BASE_URL,
            "anthropic": ZHIPU_CN_ANTHROPIC_BASE_URL,
        },
    ),
    SitePreset(
        id="global",
        label_key="provider_site_global",
        base_url=ZHIPU_GLOBAL_OPENAI_BASE_URL,
        protocol_base_urls={
            "openai_chat": ZHIPU_GLOBAL_OPENAI_BASE_URL,
            "anthropic": ZHIPU_GLOBAL_ANTHROPIC_BASE_URL,
        },
    ),
)

_ZHIPU_CODING_SITE_PRESETS: tuple[SitePreset, ...] = (
    SitePreset(
        id="cn",
        label_key="provider_site_cn",
        base_url=ZHIPU_CODING_CN_OPENAI_BASE_URL,
        protocol_base_urls={
            "openai_chat": ZHIPU_CODING_CN_OPENAI_BASE_URL,
            "anthropic": ZHIPU_CN_ANTHROPIC_BASE_URL,
        },
    ),
    SitePreset(
        id="global",
        label_key="provider_site_global",
        base_url=ZHIPU_CODING_GLOBAL_OPENAI_BASE_URL,
        protocol_base_urls={
            "openai_chat": ZHIPU_CODING_GLOBAL_OPENAI_BASE_URL,
            "anthropic": ZHIPU_GLOBAL_ANTHROPIC_BASE_URL,
        },
    ),
)

_MOONSHOT_SITE_PRESETS: tuple[SitePreset, ...] = (
    SitePreset(
        id="cn",
        label_key="provider_site_cn",
        base_url=MOONSHOT_CN_OPENAI_BASE_URL,
        protocol_base_urls={
            "openai_chat": MOONSHOT_CN_OPENAI_BASE_URL,
            "anthropic": MOONSHOT_CN_ANTHROPIC_BASE_URL,
        },
    ),
    SitePreset(
        id="global",
        label_key="provider_site_global",
        base_url=MOONSHOT_GLOBAL_OPENAI_BASE_URL,
        protocol_base_urls={
            "openai_chat": MOONSHOT_GLOBAL_OPENAI_BASE_URL,
            "anthropic": MOONSHOT_GLOBAL_ANTHROPIC_BASE_URL,
        },
    ),
)

_KIMI_CODE_SITE_PRESETS: tuple[SitePreset, ...] = (
    SitePreset(
        id="cn",
        label_key="provider_site_cn",
        base_url=KIMI_CODE_CN_ANTHROPIC_BASE_URL,
        protocol_base_urls={
            "anthropic": KIMI_CODE_CN_ANTHROPIC_BASE_URL,
            "openai_responses": KIMI_CODE_CN_OPENAI_BASE_URL,
            "openai_chat": KIMI_CODE_CN_OPENAI_BASE_URL,
        },
    ),
    SitePreset(
        id="global",
        label_key="provider_site_global",
        base_url=KIMI_CODE_GLOBAL_ANTHROPIC_BASE_URL,
        protocol_base_urls={
            "anthropic": KIMI_CODE_GLOBAL_ANTHROPIC_BASE_URL,
            "openai_responses": KIMI_CODE_GLOBAL_OPENAI_BASE_URL,
            "openai_chat": KIMI_CODE_GLOBAL_OPENAI_BASE_URL,
        },
    ),
)

_XIAOMI_TOKEN_SITE_PRESETS: tuple[SitePreset, ...] = (
    SitePreset(
        id="cn",
        label_key="provider_site_cn",
        base_url=XIAOMI_TOKEN_CN_OPENAI_BASE_URL,
        protocol_base_urls={
            "openai_chat": XIAOMI_TOKEN_CN_OPENAI_BASE_URL,
            "anthropic": XIAOMI_TOKEN_CN_ANTHROPIC_BASE_URL,
        },
    ),
    SitePreset(
        id="sgp",
        label_key="provider_site_sgp",
        base_url=XIAOMI_TOKEN_SGP_OPENAI_BASE_URL,
        protocol_base_urls={
            "openai_chat": XIAOMI_TOKEN_SGP_OPENAI_BASE_URL,
            "anthropic": XIAOMI_TOKEN_SGP_ANTHROPIC_BASE_URL,
        },
    ),
    SitePreset(
        id="ams",
        label_key="provider_site_ams",
        base_url=XIAOMI_TOKEN_AMS_OPENAI_BASE_URL,
        protocol_base_urls={
            "openai_chat": XIAOMI_TOKEN_AMS_OPENAI_BASE_URL,
            "anthropic": XIAOMI_TOKEN_AMS_ANTHROPIC_BASE_URL,
        },
    ),
)

_DASHSCOPE_SITE_PRESETS: tuple[SitePreset, ...] = (
    SitePreset(
        id="cn",
        label_key="provider_site_cn",
        base_url=DASHSCOPE_BASE_URL,
        protocol_base_urls={"openai_chat": f"{DASHSCOPE_BASE_URL}/compatible-mode/v1"},
    ),
    SitePreset(
        id="global",
        label_key="provider_site_global",
        base_url=DASHSCOPE_INTL_BASE_URL,
        protocol_base_urls={"openai_chat": f"{DASHSCOPE_INTL_BASE_URL}/compatible-mode/v1"},
    ),
)


PROVIDER_REGISTRY: dict[str, ProviderMeta] = {
    "gemini-aistudio": ProviderMeta(
        display_name="AI Studio",
        vendor_id="google",
        plan_label_key="provider_plan_gemini_aistudio",
        required_keys=["api_key"],
        optional_keys=[
            "base_url",
            "image_rpm",
            "video_rpm",
            "request_gap",
            "image_max_workers",
            "video_max_workers",
            "audio_max_workers",
        ],
        secret_keys=["api_key"],
        agent_protocols=("gemini",),
        default_agent_protocol="gemini",
        protocol_base_urls={"gemini": OFFICIAL_GOOGLE_AISTUDIO_BASE_URL.rstrip("/")},
    ),
    "gemini-vertex": ProviderMeta(
        display_name="Vertex AI",
        vendor_id="google",
        plan_label_key="provider_plan_gemini_vertex",
        required_keys=["credentials_path"],
        optional_keys=[
            "gcs_bucket",
            "image_rpm",
            "video_rpm",
            "request_gap",
            "image_max_workers",
            "video_max_workers",
            "audio_max_workers",
        ],
        secret_keys=[],
        agent_protocols=(),
        default_agent_protocol=None,
    ),
    "ark": ProviderMeta(
        display_name="火山方舟",
        vendor_id="ark",
        plan_label_key="provider_plan_payg",
        required_keys=["api_key"],
        optional_keys=["base_url", "image_max_workers", "video_max_workers"],
        secret_keys=["api_key"],
        default_base_url=ARK_BASE_URL,
        agent_protocols=("openai_chat",),
        default_agent_protocol="openai_chat",
        protocol_base_urls={"openai_chat": ARK_BASE_URL},
    ),
    "ark-agent-plan": ProviderMeta(
        display_name="火山方舟 Agent Plan",
        vendor_id="ark",
        plan_label_key="provider_plan_agent_plan",
        default_billing_mode="subscription",
        plan_risk_hint=True,
        required_keys=["api_key"],
        optional_keys=["video_max_workers", "image_max_workers", "audio_max_workers"],
        secret_keys=["api_key"],
        default_base_url=ARK_AGENT_PLAN_OPENAI_BASE_URL,
        agent_protocols=("anthropic", "openai_chat"),
        default_agent_protocol="anthropic",
        protocol_base_urls={
            "openai_chat": ARK_AGENT_PLAN_OPENAI_BASE_URL,
            "anthropic": ARK_AGENT_PLAN_ANTHROPIC_BASE_URL,
        },
    ),
    "ark-coding-plan": ProviderMeta(
        display_name="火山方舟 Coding Plan",
        vendor_id="ark",
        plan_label_key="provider_plan_coding_plan",
        default_billing_mode="subscription",
        plan_risk_hint=True,
        required_keys=["api_key"],
        optional_keys=[],
        secret_keys=["api_key"],
        default_base_url=ARK_CODING_PLAN_OPENAI_BASE_URL,
        agent_protocols=("anthropic", "openai_chat"),
        default_agent_protocol="anthropic",
        protocol_base_urls={
            "openai_chat": ARK_CODING_PLAN_OPENAI_BASE_URL,
            "anthropic": ARK_CODING_PLAN_ANTHROPIC_BASE_URL,
        },
    ),
    "grok": ProviderMeta(
        display_name="Grok",
        vendor_id="grok",
        required_keys=["api_key"],
        optional_keys=["video_max_workers", "image_max_workers", "audio_max_workers"],
        secret_keys=["api_key"],
        agent_protocols=("openai_chat",),
        default_agent_protocol="openai_chat",
        protocol_base_urls={"openai_chat": XAI_OPENAI_BASE_URL},
    ),
    "openai": ProviderMeta(
        display_name="OpenAI",
        vendor_id="openai",
        required_keys=["api_key"],
        optional_keys=["base_url", "image_max_workers", "video_max_workers"],
        secret_keys=["api_key"],
        agent_protocols=("openai_responses", "openai_chat"),
        default_agent_protocol="openai_responses",
        protocol_base_urls={
            "openai_responses": OFFICIAL_OPENAI_BASE_URL,
            "openai_chat": OFFICIAL_OPENAI_BASE_URL,
        },
    ),
    "anthropic": ProviderMeta(
        display_name="Anthropic",
        vendor_id="anthropic",
        required_keys=["api_key"],
        optional_keys=["base_url"],
        secret_keys=["api_key"],
        default_base_url=OFFICIAL_ANTHROPIC_BASE_URL,
        agent_protocols=("anthropic",),
        default_agent_protocol="anthropic",
        protocol_base_urls={"anthropic": OFFICIAL_ANTHROPIC_BASE_URL},
    ),
    "deepseek": ProviderMeta(
        display_name="DeepSeek",
        vendor_id="deepseek",
        required_keys=["api_key"],
        optional_keys=["base_url"],
        secret_keys=["api_key"],
        default_base_url=DEEPSEEK_OPENAI_BASE_URL,
        agent_protocols=("anthropic", "openai_chat"),
        default_agent_protocol="anthropic",
        protocol_base_urls={
            "openai_chat": DEEPSEEK_OPENAI_BASE_URL,
            "anthropic": DEEPSEEK_ANTHROPIC_BASE_URL,
        },
    ),
    "vidu": ProviderMeta(
        display_name="Vidu",
        vendor_id="vidu",
        required_keys=["api_key"],
        optional_keys=["base_url", "image_max_workers", "video_max_workers"],
        secret_keys=["api_key"],
    ),
    "dashscope": ProviderMeta(
        display_name="阿里百炼",
        vendor_id="dashscope",
        required_keys=["api_key"],
        # wan3_base_url：万相 3.0 走独立 maas 域名，且域名里含地域与 workspace，
        # 无法由通用 base_url 派生，故单列一键。仅 wan3.0-video 的请求消费它（见
        # lib/backends/video_backends/dashscope.py），留空则该模型回落通用 base_url。
        optional_keys=["base_url", "wan3_base_url", "image_max_workers", "video_max_workers", "audio_max_workers"],
        secret_keys=["api_key"],
        default_base_url=DASHSCOPE_BASE_URL,
        site_presets=_DASHSCOPE_SITE_PRESETS,
        agent_protocols=("openai_chat",),
        default_agent_protocol="openai_chat",
        protocol_base_urls={"openai_chat": f"{DASHSCOPE_BASE_URL}/compatible-mode/v1"},
    ),
    "minimax": ProviderMeta(
        display_name="MiniMax",
        vendor_id="minimax",
        plan_label_key="provider_plan_payg",
        required_keys=["api_key"],
        optional_keys=["base_url", "image_max_workers", "video_max_workers", "audio_max_workers"],
        secret_keys=["api_key"],
        default_base_url=MINIMAX_BASE_URL,
        site_presets=_MINIMAX_SITE_PRESETS,
        agent_protocols=("anthropic", "openai_chat"),
        default_agent_protocol="anthropic",
        protocol_base_urls={
            "openai_chat": MINIMAX_BASE_URL,
            "anthropic": MINIMAX_CN_ANTHROPIC_BASE_URL,
        },
    ),
    "minimax-coding-plan": ProviderMeta(
        display_name="MiniMax Coding Plan",
        vendor_id="minimax",
        plan_label_key="provider_plan_coding_plan",
        default_billing_mode="subscription",
        plan_risk_hint=True,
        required_keys=["api_key"],
        optional_keys=["base_url"],
        secret_keys=["api_key"],
        default_base_url=MINIMAX_BASE_URL,
        site_presets=_MINIMAX_SITE_PRESETS,
        agent_protocols=("anthropic", "openai_chat"),
        default_agent_protocol="anthropic",
        protocol_base_urls={
            "openai_chat": MINIMAX_BASE_URL,
            "anthropic": MINIMAX_CN_ANTHROPIC_BASE_URL,
        },
    ),
    "zhipu": ProviderMeta(
        display_name="智谱 GLM",
        vendor_id="zhipu",
        plan_label_key="provider_plan_payg",
        required_keys=["api_key"],
        optional_keys=["base_url"],
        secret_keys=["api_key"],
        default_base_url=ZHIPU_CN_OPENAI_BASE_URL,
        site_presets=_ZHIPU_SITE_PRESETS,
        agent_protocols=("anthropic", "openai_chat"),
        default_agent_protocol="anthropic",
        protocol_base_urls={
            "openai_chat": ZHIPU_CN_OPENAI_BASE_URL,
            "anthropic": ZHIPU_CN_ANTHROPIC_BASE_URL,
        },
    ),
    "zhipu-coding-plan": ProviderMeta(
        display_name="智谱 GLM Coding Plan",
        vendor_id="zhipu",
        plan_label_key="provider_plan_coding_plan",
        default_billing_mode="subscription",
        plan_risk_hint=True,
        required_keys=["api_key"],
        optional_keys=["base_url"],
        secret_keys=["api_key"],
        default_base_url=ZHIPU_CODING_CN_OPENAI_BASE_URL,
        site_presets=_ZHIPU_CODING_SITE_PRESETS,
        agent_protocols=("anthropic", "openai_chat"),
        default_agent_protocol="anthropic",
        protocol_base_urls={
            "openai_chat": ZHIPU_CODING_CN_OPENAI_BASE_URL,
            "anthropic": ZHIPU_CN_ANTHROPIC_BASE_URL,
        },
    ),
    "moonshot": ProviderMeta(
        display_name="Moonshot / Kimi",
        vendor_id="moonshot",
        plan_label_key="provider_plan_payg",
        required_keys=["api_key"],
        optional_keys=["base_url"],
        secret_keys=["api_key"],
        default_base_url=MOONSHOT_CN_OPENAI_BASE_URL,
        site_presets=_MOONSHOT_SITE_PRESETS,
        agent_protocols=("anthropic", "openai_chat"),
        default_agent_protocol="anthropic",
        protocol_base_urls={
            "openai_chat": MOONSHOT_CN_OPENAI_BASE_URL,
            "anthropic": MOONSHOT_CN_ANTHROPIC_BASE_URL,
        },
    ),
    "kimi-code": ProviderMeta(
        display_name="Kimi Code",
        vendor_id="moonshot",
        plan_label_key="provider_plan_kimi_code",
        default_billing_mode="subscription",
        plan_risk_hint=True,
        required_keys=["api_key"],
        optional_keys=["base_url"],
        secret_keys=["api_key"],
        default_base_url=KIMI_CODE_CN_ANTHROPIC_BASE_URL,
        site_presets=_KIMI_CODE_SITE_PRESETS,
        agent_protocols=("anthropic", "openai_responses", "openai_chat"),
        default_agent_protocol="anthropic",
        protocol_base_urls={
            "anthropic": KIMI_CODE_CN_ANTHROPIC_BASE_URL,
            "openai_responses": KIMI_CODE_CN_OPENAI_BASE_URL,
            "openai_chat": KIMI_CODE_CN_OPENAI_BASE_URL,
        },
    ),
    "xiaomi": ProviderMeta(
        display_name="小米 MiMo",
        vendor_id="xiaomi",
        plan_label_key="provider_plan_payg",
        required_keys=["api_key"],
        optional_keys=["base_url"],
        secret_keys=["api_key"],
        default_base_url=XIAOMI_OPENAI_BASE_URL,
        agent_protocols=("anthropic", "openai_chat"),
        default_agent_protocol="anthropic",
        protocol_base_urls={
            "openai_chat": XIAOMI_OPENAI_BASE_URL,
            "anthropic": XIAOMI_ANTHROPIC_BASE_URL,
        },
    ),
    "xiaomi-token-plan": ProviderMeta(
        display_name="小米 MiMo Token Plan",
        vendor_id="xiaomi",
        plan_label_key="provider_plan_token_plan",
        default_billing_mode="subscription",
        plan_risk_hint=True,
        required_keys=["api_key"],
        optional_keys=["base_url"],
        secret_keys=["api_key"],
        default_base_url=XIAOMI_TOKEN_CN_OPENAI_BASE_URL,
        site_presets=_XIAOMI_TOKEN_SITE_PRESETS,
        agent_protocols=("anthropic", "openai_chat"),
        default_agent_protocol="anthropic",
        protocol_base_urls={
            "openai_chat": XIAOMI_TOKEN_CN_OPENAI_BASE_URL,
            "anthropic": XIAOMI_TOKEN_CN_ANTHROPIC_BASE_URL,
        },
    ),
    "kling": ProviderMeta(
        display_name="可灵 Kling",
        vendor_id="kling",
        required_keys=["api_key", "access_key", "secret_key"],
        optional_keys=["base_url", "image_max_workers", "video_max_workers"],
        secret_keys=["api_key", "access_key", "secret_key"],
        credential_groups=[["api_key"], ["access_key", "secret_key"]],
        default_base_url="https://api-beijing.klingai.com/v1",
    ),
    "modelgo": ProviderMeta(
        display_name="ModelGo",
        vendor_id="modelgo",
        sponsor=SponsorMeta(
            url=(
                "https://modelgo.ai/?utm_source=arcreel&utm_medium=sponsorship"
                "&utm_content=app&campaign_id=arcreel&ad_group_id=app"
            ),
            tagline_key="provider_sponsor_modelgo_tagline",
            benefit_key="provider_sponsor_modelgo_benefit",
        ),
        required_keys=["api_key"],
        secret_keys=["api_key"],
        optional_keys=["image_max_workers", "video_max_workers"],
        default_base_url=MODELGO_OPENAI_BASE_URL,
        agent_protocols=("openai_chat", "openai_responses", "anthropic"),
        default_agent_protocol="openai_chat",
        protocol_base_urls={
            "openai_chat": MODELGO_OPENAI_BASE_URL,
            "openai_responses": MODELGO_OPENAI_BASE_URL,
            "anthropic": MODELGO_ROOT,
        },
    ),
    "agnes": ProviderMeta(
        display_name="Agnes",
        vendor_id="agnes",
        required_keys=["api_key"],
        optional_keys=["base_url", "image_max_workers", "video_max_workers"],
        secret_keys=["api_key"],
        default_base_url=AGNES_BASE_URL,
        # Agnes 视频上游对并发敏感，出厂串行（默认 1）避免主动制造 503 Service busy；
        # 用户可经 video_max_workers 覆盖。其余 lane 未声明，走全局默认。
        default_concurrency={"video": 1},
        agent_protocols=("openai_chat",),
        default_agent_protocol="openai_chat",
        protocol_base_urls={"openai_chat": AGNES_BASE_URL},
    ),
}


_ENDPOINT_TO_WIRE_PROTOCOL: Mapping[str, str] = {
    "anthropic-messages": "anthropic",
    "openai-responses": "openai_responses",
    "openai-chat": "openai_chat",
    "dashscope-chat": "openai_chat",
    "ark-chat": "openai_chat",
    "agnes-chat": "openai_chat",
    "grok-chat": "openai_chat",
    "gemini-generate": "gemini",
}


def endpoint_to_wire_protocol(endpoint: str | None) -> str | None:
    """将文本调用端点键映射为对应的 Agent 线协议；非文本或未知端点返回 ``None``。"""
    if not endpoint:
        return None
    return _ENDPOINT_TO_WIRE_PROTOCOL.get(endpoint)


def effective_builtin_agent_protocols(
    provider_id: str,
    *,
    media_type: str,
    model_protocols: tuple[str, ...] | list[str] | None = None,
    model_default: str | None = None,
) -> tuple[tuple[str, ...], str | None]:
    """解析单个内置供应商模型行生效的 Agent 线协议路由集合与默认优先路由。

    - 非文本模型或通道本身未声明可用 Agent 协议（如 Vertex AI）返回 ``((), None)``；
    - 模型行显式声明 ``model_protocols`` 时，按通道允许集合收窄（仅保留代码注册表支持的协议）；
      未声明时继承通道默认 ``ProviderMeta.agent_protocols``；
    - 默认优先路由优先取模型行声明的 ``model_default``（若位于生效集合内），否则回落通道默认或首项。
    """
    if media_type != "text":
        return (), None
    meta = PROVIDER_REGISTRY.get(provider_id)
    if meta is None or not meta.agent_protocols:
        return (), None
    channel_allowed = set(meta.agent_protocols)
    if model_protocols is not None:
        routes = tuple(dict.fromkeys(p for p in model_protocols if p in channel_allowed))
    else:
        routes = meta.agent_protocols
    if not routes:
        return (), None
    if model_default and model_default in routes:
        default = model_default
    elif meta.default_agent_protocol and meta.default_agent_protocol in routes:
        default = meta.default_agent_protocol
    else:
        default = routes[0]
    return routes, default


def resolve_builtin_protocol_base_url(
    provider_id: str,
    wire_protocol: str,
    configured_base_url: str | None = None,
) -> str | None:
    """在凭证配置的站点或代理内解析已声明协议的基础地址。"""
    meta = PROVIDER_REGISTRY.get(provider_id)
    if meta is None or wire_protocol not in meta.agent_protocols:
        return None
    cleaned = (configured_base_url or "").strip().rstrip("/")
    for preset in meta.site_presets:
        if cleaned == preset.base_url.rstrip("/") or cleaned in {
            u.rstrip("/") for u in preset.protocol_base_urls.values()
        }:
            return preset.protocol_base_urls.get(wire_protocol)

    protocol_url = meta.protocol_base_urls.get(wire_protocol)
    default_url = (meta.default_base_url or "").rstrip("/")
    official_urls = {u.rstrip("/") for u in meta.protocol_base_urls.values() if u}
    if not cleaned or cleaned == default_url or cleaned in official_urls:
        return protocol_url
    if len(official_urls) <= 1 or (default_url and (protocol_url or "").rstrip("/") == default_url):
        return cleaned
    return None
