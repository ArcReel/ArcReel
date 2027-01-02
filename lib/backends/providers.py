"""供应商调用的共享词汇：供应商名称常量与调用的类型 / 状态 / 来源。

供应商名称供 image_backends / video_backends 共用；调用词汇（``CallType`` / ``CallStatus`` /
``CallPurpose``）供记账层、仓储与路由共用——``api_calls`` 的状态与来源取值只在这里定义一次，
调用点不再各写字符串字面量。
"""

from enum import StrEnum

from arcreel_catalog_core import DecisionFacts, MediaType

PROVIDER_GEMINI = "gemini"
PROVIDER_ARK = "ark"
PROVIDER_ARK_AGENT_PLAN = "ark-agent-plan"
PROVIDER_BREEZEBLUE = "breezeblue"
PROVIDER_GROK = "grok"
PROVIDER_OPENAI = "openai"
PROVIDER_VIDU = "vidu"
PROVIDER_DASHSCOPE = "dashscope"
PROVIDER_MINIMAX = "minimax"
PROVIDER_KLING = "kling"
PROVIDER_AGNES = "agnes"
PROVIDER_ANTHROPIC = "anthropic"
PROVIDER_OPENROUTER = "openrouter"
CUSTOM_PROVIDER_PREFIX = "custom-"
CUSTOM_ENDPOINT_KEY_PREFIX = "ce-"
COMFYUI_DISCOVERY_FORMAT = "comfyui"


AGENT_PROVIDER_PREFIX = "agent-"


def is_agent_provider(provider_id: str) -> bool:
    """``provider_id`` 是否为智能体接入记账的形态（``agent-<接入 id>``）。"""
    return (
        provider_id.isascii()
        and provider_id.startswith(AGENT_PROVIDER_PREFIX)
        and provider_id[len(AGENT_PROVIDER_PREFIX) :].isdecimal()
    )


def agent_provider_id(credential_id: int) -> str:
    return f"{AGENT_PROVIDER_PREFIX}{credential_id}"


def parse_agent_provider_id(provider_id: str) -> int:
    if not is_agent_provider(provider_id):
        raise ValueError("Expected an agent provider ID of the form agent-3")
    return int(provider_id[len(AGENT_PROVIDER_PREFIX) :])


def is_custom_provider(provider_id: str) -> bool:
    """判断是否为自定义供应商的 provider_id。"""
    return provider_id.startswith(CUSTOM_PROVIDER_PREFIX)


def make_provider_id(db_id: int) -> str:
    """构造自定义供应商的 provider_id 字符串，如 'custom-3'。"""
    return f"{CUSTOM_PROVIDER_PREFIX}{db_id}"


def parse_provider_id(provider_id: str) -> int:
    """从 'custom-3' 格式的 provider_id 提取数据库 ID。

    Raises:
        ValueError: 如果格式不正确
    """
    suffix = provider_id.removeprefix(CUSTOM_PROVIDER_PREFIX)
    if not is_custom_provider(provider_id) or not suffix.isascii() or not suffix.isdecimal():
        raise ValueError("Expected a custom provider ID of the form custom-3")
    return int(suffix)


def is_comfyui_protocol(discovery_format: str) -> bool:
    """该供应商是否声明了 ComfyUI 协议。"""
    return discovery_format == COMFYUI_DISCOVERY_FORMAT


CallType = MediaType
CALL_TYPE_IMAGE: CallType = "image"
CALL_TYPE_VIDEO: CallType = "video"
CALL_TYPE_TEXT: CallType = "text"
CALL_TYPE_AUDIO: CallType = "audio"
CALL_TYPE_DECISION: CallType = "decision"


GEMINI_DECISION_FACTS = DecisionFacts(
    image_input=True,
    video_input=True,
    audio_input=True,
    document_input=True,
    score_confidence=True,
    max_questions_per_request=1000,
    resolutions=("low", "medium", "high", "ultra_high"),
)
SYSTEMONE_FACTS = DecisionFacts(
    image_input=True,
    score_confidence=True,
    max_questions_per_request=16,
    max_images_per_request=16,
    max_images_per_question=4,
)
OPENAI_DECISION_FACTS = DecisionFacts(
    image_input=True,
    score_confidence=True,
    max_questions_per_request=400,
    resolutions=("low", "high", "auto", "original"),
)


def decision_defaults(endpoint: str, model_id: str) -> DecisionFacts:
    if endpoint in ("gemini-decisions", "gemini-vertex-decisions"):
        return GEMINI_DECISION_FACTS
    if endpoint == "openai-decisions":
        return OPENAI_DECISION_FACTS
    if endpoint == "systemone":
        return DecisionFacts(score_confidence=True) if model_id.startswith("agnes-sys1-") else SYSTEMONE_FACTS
    raise ValueError(f"Unknown decision endpoint: {endpoint}")


class CallStatus(StrEnum):
    """一次供应商调用的状态。与任务状态是两套词汇，互不取用。

    ``cancelled`` 是用户放弃的调用（零费用），与 ``failed`` 分开，免得取消污染失败率。
    """

    PENDING = "pending"
    SUCCESS = "success"
    FAILED = "failed"
    CANCELLED = "cancelled"


class CallPurpose(StrEnum):
    """一次供应商调用被发起的原因。

    生成任务经 ``api_calls.task_id`` 回指它服务的任务，其余是无任务的调用各自的来源。
    """

    MEDIA_EVALUATION = "media_evaluation"
    SCRIPT_GENERATION = "script_generation"
    EPISODE_PLANNING = "episode_planning"
    PROJECT_OVERVIEW = "project_overview"
    STYLE_ANALYSIS = "style_analysis"
    ASSISTANT_SESSION = "assistant_session"
    ENDPOINT_TRIAL = "endpoint_trial"
    GENERATION_TASK = "generation_task"


def require_provider_pair(kind: str, backend: object | None, provider_id: str | None) -> None:
    """构造期成对不变量：媒体/文本 backend 与其解析层 registry provider_id 必须同在同缺。

    记账 provider 一律取解析层 provider_id（单一真相源），backend 仅承担生成调用与日志/错误
    上下文。二者缺一即为装配错误：backend 有而 provider_id 无 → 记账失去身份来源；provider_id
    有而 backend 无 → 声明了该 lane 却没有可用 backend。此处一次性拦截，调用期不再逐次校验、
    也不设豁免名单。
    """
    if (backend is None) != (provider_id is None):
        raise ValueError(
            f"{kind} backend 与 provider_id 必须成对提供："
            f"backend={'set' if backend is not None else 'None'}, provider_id={provider_id!r}"
        )


_VIDEO_AUDIO_ALWAYS_BILLED_PROVIDERS = frozenset({"gemini-aistudio"})


def video_audio_always_billed(provider_id: str | None) -> bool:
    """该 provider 是否无视请求值恒按含音档出账。

    AI Studio 与 Vertex 共用 Veo 通道，但只有 AI Studio 恒按有声档计费。
    """
    return provider_id is not None and provider_id in _VIDEO_AUDIO_ALWAYS_BILLED_PROVIDERS
