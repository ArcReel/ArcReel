import hashlib
import hmac
import ipaddress
import json
import re
import socket
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx2

from lib.backends.http_status_errors import (
    ArtifactDownloadError,
    InvalidProviderResponseError,
    ProviderResponseError,
    ProviderTaskFailedError,
    provider_http_status_code,
)
from lib.billing.call_failure import CONTENT_POLICY_PROVIDER_CODES
from lib.catalog import query
from lib.config.registry import PROVIDER_REGISTRY

_LOCAL = tuple(
    "." + name
    for name in [
        "local",
        "internal",
        "lan",
        "corp",
        "home",
        "intranet",
        "arpa",
        "onion",
        "ts.net",
        "localhost",
        "test",
        "example",
        "invalid",
    ]
)
_PAAS = [
    "workers.dev",
    "pages.dev",
    "vercel.app",
    "netlify.app",
    "onrender.com",
    "hf.space",
    "fly.dev",
    "railway.app",
    "zeabur.app",
    "run.app",
    "trycloudflare.com",
    "ngrok-free.app",
    "ngrok.io",
    "duckdns.org",
    "ddns.net",
    "synology.me",
    "nip.io",
    "sslip.io",
    "openai.azure.com",
    "cognitiveservices.azure.com",
    "amazonaws.com",
]
_TWO_PART = {
    "com.cn",
    "net.cn",
    "org.cn",
    "gov.cn",
    "ac.cn",
    "co.uk",
    "org.uk",
    "ac.uk",
    "co.jp",
    "ne.jp",
    "or.jp",
    "com.hk",
    "org.hk",
    "com.tw",
    "org.tw",
    "com.sg",
    "com.au",
    "net.au",
    "org.au",
    "co.kr",
    "or.kr",
    "co.in",
    "com.br",
    "com.mx",
    "co.nz",
    "co.za",
    "com.tr",
    "com.ua",
    "com.ru",
    "org.ru",
    "net.ru",
    "com.vn",
    "com.my",
    "co.id",
    "com.ph",
}
_SECRET = re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b|\barc-[0-9a-f]{32}\b")
_IDENTIFIER = re.compile(r"[0-9a-fA-F]{12,}|\d{11,}")
_PART = re.compile(r"[a-z0-9][a-z0-9._:+-]*")
_MCP_CLIENT_SLUG = re.compile(r"[a-z0-9][a-z0-9._-]{0,47}")
_MCP_CLIENT_VERSION_SUFFIX = re.compile(r"(?:\s+v?\d+(?:\.\d+)*)$", re.IGNORECASE)
_MCP_CLIENT_ALIASES = {
    "antigravity": "antigravity",
    "cherry-studio": "cherry-studio",
    "cherrystudio": "cherry-studio",
    "claude": "claude",
    "claude-ai": "claude-ai",
    "claude-code": "claude-code",
    "claudecode": "claude-code",
    "claude-desktop": "claude-desktop",
    "cline": "cline",
    "codeium-windsurf": "windsurf",
    "codex": "codex",
    "codex-cli": "codex",
    "codex-mcp-client": "codex",
    "coze": "coze",
    "cursor": "cursor",
    "cursor-vscode": "cursor",
    "dify": "dify",
    "fastgpt": "fastgpt",
    "gemini-cli": "gemini-cli",
    "github-copilot": "copilot",
    "kiro": "kiro",
    "lobechat": "lobechat",
    "mcp-inspector": "mcp-inspector",
    "n8n": "n8n",
    "openai-codex": "codex",
    "openclaw": "openclaw",
    "openclaw-mcp": "openclaw",
    "opencode": "opencode",
    "roo-cline": "roo-code",
    "roo-code": "roo-code",
    "trae": "trae",
    "visual-studio-code": "vscode",
    "vscode": "vscode",
    "windsurf": "windsurf",
    "zed": "zed",
}
_GENERIC_USER_AGENTS = frozenset(
    {
        "aiohttp",
        "axios",
        "curl",
        "fetch",
        "go-http-client",
        "got",
        "http",
        "httpx",
        "java",
        "mcp",
        "mozilla",
        "node",
        "node-fetch",
        "okhttp",
        "python",
        "python-httpx",
        "python-requests",
        "python-urllib",
        "requests",
        "superagent",
        "undici",
        "urllib",
        "wget",
    }
)


def _official_hosts() -> dict[str, str]:
    hosts = {}
    for provider, meta in PROVIDER_REGISTRY.items():
        urls = [meta.default_base_url, *meta.protocol_base_urls.values()]
        for preset in meta.site_presets:
            urls.extend([preset.base_url, *preset.protocol_base_urls.values()])
        for url in urls:
            if url and (host := urlsplit(url).hostname):
                hosts[host] = f"official:{meta.vendor_id or provider}"
    for vendor, names in {
        "google": "generativelanguage.googleapis.com aiplatform.googleapis.com",
        "openai": "api.openai.com",
        "anthropic": "api.anthropic.com",
        "dashscope": "dashscope.aliyuncs.com dashscope-intl.aliyuncs.com",
        "ark": "ark.cn-beijing.volces.com",
        "grok": "api.x.ai",
        "deepseek": "api.deepseek.com",
        "vidu": "api.vidu.cn api.vidu.com",
        "minimax": "api.minimax.chat api.minimaxi.com api.minimax.io",
        "kling": "api.klingai.com",
        "zhipu": "open.bigmodel.cn api.z.ai",
        "moonshot": "api.moonshot.cn api.moonshot.ai api.kimi.com api.kimi.ai",
        "xiaomi": "api.xiaomimimo.com",
        "modelgo": "api.modelgo.ai",
    }.items():
        for host in names.split():
            hosts[host] = f"official:{vendor}"
    return hosts


_OFFICIAL = _official_hosts()


def normalize_provider_host(base_url: str | None, *, builtin_provider_id: str | None = None) -> str:
    url = (base_url or "").strip()
    if not url:
        if builtin_provider_id and (meta := PROVIDER_REGISTRY.get(builtin_provider_id)):
            return f"official:{meta.vendor_id or builtin_provider_id}"
        return "unset"
    if "://" not in url:
        return "invalid"
    try:
        host = (urlsplit(url).hostname or "").strip(".").encode("idna").decode("ascii").lower()
        if not host:
            return "invalid"
    except ValueError:
        return "invalid"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:
            ip = ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError, ValueError:
            ip = None
    if ip:
        if ip.is_loopback:
            return "loopback"
        if ip.is_private or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return "private_ip"
        return "public_ip"
    if not re.fullmatch(r"[a-z0-9._-]+", host) or _SECRET.search(host):
        return "invalid"
    if "." not in host or host.endswith(_LOCAL):
        return "local_or_intranet"
    if host == "arc-reel.com" or host.endswith(".arc-reel.com"):
        return "api.arc-reel.com"
    if host in _OFFICIAL:
        return _OFFICIAL[host]
    if host in {"agnes-ai.cn", "agnes-ai.com"} or host.endswith((".agnes-ai.cn", ".agnes-ai.com")):
        return "official:agnes"
    if host.endswith((".dashscope.aliyuncs.com", ".dashscope-intl.aliyuncs.com", ".maas.aliyuncs.com")):
        return "official:dashscope"
    if host.endswith(".xiaomimimo.com"):
        return "official:xiaomi"
    if host.startswith("ark.") and host.endswith(".volces.com"):
        return "official:ark"
    if host.endswith(".googleapis.com") and host.removesuffix(".googleapis.com").endswith("-aiplatform"):
        return "official:google"
    for suffix in _PAAS:
        if host == suffix or host.endswith("." + suffix):
            return f"paas:{suffix}"
    labels = host.split(".")
    root = ".".join(labels[-2:])
    if root in _TWO_PART:
        return ".".join(labels[-3:]) if len(labels) >= 3 else "invalid"
    return root


def normalize_model_id(raw_model_id: str | None, *, entry_binding: str | None = None) -> tuple[str, bool]:
    if entry_binding and any(
        (bound := query.find_bound_entry(entry_binding, media)) is not None
        and query.entry_source(bound.key) != "user_created"
        for media in ("text", "image", "video", "audio")
    ):
        return entry_binding, True
    raw = re.sub(r"\[1m\]$", "", (raw_model_id or "").strip(), flags=re.IGNORECASE)
    if not raw:
        return "unknown", False
    if (entry := query.find_entry(raw)) is not None and query.entry_source(entry.key) != "user_created":
        return query.entry_ref(entry), True
    lower = raw.lower()
    basename = lower.rsplit("/", 1)[-1]
    if (
        len(raw) > 64
        or not raw.isascii()
        or lower.startswith(("/", "~", "ft:", "arn:", "ep-"))
        or basename.startswith(("ft:", "arn:", "ep-"))
        or raw.count("/") > 1
        or _SECRET.search(raw)
        or _IDENTIFIER.search(raw)
        or not all(_PART.fullmatch(part) for part in lower.split("/"))
    ):
        return "custom_redacted", False
    return basename, False


def anon_ref(instance_id: str, value: str) -> str:
    return hmac.new(instance_id.encode(), value.encode(), hashlib.sha256).hexdigest()[:12]


def _clean_mcp_client(raw: str) -> str | None:
    text = raw.strip()
    if not text:
        return None
    if len(text) > 96 or any(mark in text for mark in ("://", "@", "\\", "~")) or _SECRET.search(text):
        return "custom_client"
    if "/" in text:
        left, _, right = text.partition("/")
        if not left or "/" in right or not re.match(r"^v?\d", right, re.IGNORECASE):
            return "custom_client"
        text = left.strip()
    text = _MCP_CLIENT_VERSION_SUFFIX.sub("", text).strip()
    slug = re.sub(r"[\s_]+", "-", text.lower()).strip("-")
    if not slug:
        return None
    if canonical := _MCP_CLIENT_ALIASES.get(slug):
        return canonical
    if not slug.isascii() or _IDENTIFIER.search(slug) or not _MCP_CLIENT_SLUG.fullmatch(slug):
        return "custom_client"
    return slug


def normalize_mcp_client_name(
    client_name: str | None = None,
    *,
    vendor_client: str | None = None,
    user_agent: str | None = None,
) -> str:
    if isinstance(client_name, str) and client_name.strip():
        return _clean_mcp_client(client_name) or "unknown"
    if isinstance(vendor_client, str) and vendor_client.strip():
        return _clean_mcp_client(vendor_client) or "unknown"
    if isinstance(user_agent, str) and user_agent.strip():
        product = user_agent.strip().split()[0]
        cleaned = _clean_mcp_client(product)
        if cleaned and cleaned != "custom_client" and cleaned not in _GENERIC_USER_AGENTS:
            return cleaned
    return "unknown"


def _exception_chain(exc: BaseException | None) -> Iterator[BaseException]:
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)


def _exception_http_status(exc: BaseException) -> int | None:
    with suppress(Exception):
        status = provider_http_status_code(exc)
        if isinstance(status, int) and 100 <= status <= 599:
            return int(status)
    return None


def classify_transport_error(exc: BaseException | None) -> str | None:
    for current in _exception_chain(exc):
        status = _exception_http_status(current)
        if status is not None:
            if status in (408, 504):
                return "timeout"
            if status in (401, 402, 403, 429):
                return f"http_{status}"
            if 400 <= status < 500:
                return "http_4xx"
            if 500 <= status < 600:
                return "http_5xx"
        if isinstance(current, TimeoutError | httpx2.TimeoutException) or type(current).__name__ == "APITimeoutError":
            return "timeout"
        if (
            isinstance(current, ConnectionError | httpx2.NetworkError | httpx2.ProxyError)
            or type(current).__name__ == "APIConnectionError"
        ):
            return "network_error"
    return None


@dataclass(frozen=True, slots=True)
class TaskFailure:
    code: str = "internal_error"
    http_status: int | None = None
    stage: str | None = None


def _provider_failure_code(exc: BaseException) -> str | None:
    # 只复用记账层的策略码白名单。记账结果本身还包含原文、参数和任意领域码。
    code = exc.provider_code if isinstance(exc, ProviderResponseError) else getattr(exc, "code", None)
    if not isinstance(code, str):
        return None
    code = code.lower()
    if code in CONTENT_POLICY_PROVIDER_CODES or code == "content_policy":
        return "content_policy"
    if code in {"insufficient_quota", "quota_exceeded", "insufficient_balance"}:
        return "quota_exceeded"
    if code in {"invalid_parameter", "invalid_argument", "invalid_request_error", "invalid_param"}:
        return "invalid_parameter"
    if code in {"rate_limit_exceeded", "rate_limited"}:
        return "rate_limited"
    return None


def classify_task_failure(exc: BaseException) -> TaskFailure:
    """仅返回可上报的低基数提示。最终任务码及是否已提交以落库终态为准。"""
    chain = list(_exception_chain(exc))
    status = next((s for e in chain if (s := _exception_http_status(e)) is not None), None)
    transport = classify_transport_error(exc)
    provider = next((code for e in chain if (code := _provider_failure_code(e))), None)
    if any(isinstance(e, ArtifactDownloadError) for e in chain):
        return TaskFailure("artifact_download_failed", status, "download")
    if any(isinstance(e, ProviderTaskFailedError) for e in chain):
        return TaskFailure(provider or "provider_task_failed", status, "poll")
    if code := transport or provider:
        return TaskFailure(code, status)
    if any(isinstance(e, InvalidProviderResponseError | json.JSONDecodeError | httpx2.DecodingError) for e in chain):
        return TaskFailure("invalid_response", status, "parse")
    return TaskFailure(http_status=status)
