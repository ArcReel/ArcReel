import hashlib
import hmac
import ipaddress
import re
import socket
from collections.abc import Iterator
from contextlib import suppress
from urllib.parse import urlsplit

import httpx2

from lib.backends.http_status_errors import provider_http_status_code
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
    "antigravity-client": "antigravity",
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
    "codex-arcreel": "codex",
    "codex-cli": "codex",
    "codex-mcp-client": "codex",
    "coze": "coze",
    "cursor": "cursor",
    "cursor-vscode": "cursor",
    "dify": "dify",
    "dsh-mcp-client": "dsh",
    "fastgpt": "fastgpt",
    "gemini-cli": "gemini-cli",
    "github-copilot": "copilot",
    "kiro": "kiro",
    "lobechat": "lobechat",
    "mcp-inspector": "mcp-inspector",
    "muse": "muse",
    "muse-custom-connector": "muse",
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
    "workbuddy": "workbuddy",
    "workbuddy-agent": "workbuddy",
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
        "breezeblue": "api.breeze.blue",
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


def _is_ip_address(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def normalize_model_id(raw_model_id: str | None, *, entry_binding: str | None = None) -> tuple[str, bool]:
    if entry_binding and any(
        (bound := query.find_bound_entry(entry_binding, media)) is not None
        and query.entry_source(bound.key) != "user_created"
        for media in ("text", "image", "video", "audio", "decision")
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
        or _is_ip_address(basename)
        or not all(_PART.fullmatch(part) for part in lower.split("/"))
    ):
        return "custom_redacted", False
    return basename, False


def normalize_error_type(value: str | None) -> str | None:
    """只收节点和异常的技术类型名，保留模块限定名与大小写。"""
    if not value or not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_.:-]{0,95}", value):
        return None
    if _SECRET.search(value) or _IDENTIFIER.search(value) or value.lower().startswith(("sk-", "ghp_", "arcreel-sess-")):
        return None
    return value


def normalize_mcp_error_code(value: str | None) -> str | None:
    code = (value or "").strip()
    if not code:
        return None
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", code) or _SECRET.search(code) or _IDENTIFIER.search(code):
        return "tool_error"
    return code


def normalize_mcp_error_detail(value: str | None) -> str | None:
    if not value or len(value) > 80 or not re.fullmatch(r"[a-z0-9_]+(?:\.[a-z0-9_]+){0,2}:[a-z][a-z0-9_]{0,47}", value):
        return None
    if _SECRET.search(value) or _IDENTIFIER.search(value):
        return None
    return value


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
    if not slug or slug in _GENERIC_USER_AGENTS:
        return None
    if canonical := _MCP_CLIENT_ALIASES.get(slug):
        return canonical
    if not _MCP_CLIENT_SLUG.fullmatch(slug) or _IDENTIFIER.search(slug) or _is_ip_address(slug):
        return "custom_client"
    return slug


def normalize_mcp_client_name(
    client_name: str | None = None,
    *,
    vendor_client: str | None = None,
    user_agent: str | None = None,
) -> str:
    for name in (client_name, vendor_client):
        if isinstance(name, str) and (cleaned := _clean_mcp_client(name)):
            return cleaned
    if isinstance(user_agent, str) and user_agent.strip():
        product = user_agent.strip().split()[0]
        cleaned = _clean_mcp_client(product)
        if cleaned and cleaned != "custom_client":
            return cleaned
    return "unknown"


def exception_chain(exc: BaseException | None) -> Iterator[BaseException]:
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)


def exception_http_status(exc: BaseException) -> int | None:
    with suppress(Exception):
        status = provider_http_status_code(exc)
        if isinstance(status, int) and 100 <= status <= 599:
            return int(status)
    return None


def classify_transport_error(exc: BaseException | None) -> str | None:
    for current in exception_chain(exc):
        status = exception_http_status(current)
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
