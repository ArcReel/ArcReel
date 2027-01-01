import os
import socket
import urllib.request
from collections.abc import Callable, Mapping
from urllib.parse import SplitResult, urlsplit, urlunsplit

CLI_PROXY_ENV = "ARCREEL_CLI_PROXY"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_PROXY_KEYS = frozenset({"http_proxy", "https_proxy", "all_proxy"})
_SCHEME_MAP = {
    "http": "http",
    "https": "https",
    "socks": "socks5h",
    "socks5": "socks5h",
    "socks5h": "socks5h",
}


def _probe_tcp(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.2):
            return True
    except OSError:
        return False


def normalize_cli_proxy_url(raw: str, *, default_scheme: str = "http") -> str | None:
    text = raw.strip()
    if not text or any(ch.isspace() or ord(ch) < 32 for ch in text):
        return None
    candidate = text if "://" in text else f"{default_scheme}://{text}"
    try:
        parts = urlsplit(candidate)
        port = parts.port
    except ValueError:
        return None
    mapped_scheme = _SCHEME_MAP.get(parts.scheme.lower())
    if not mapped_scheme or not parts.hostname:
        return None
    if port is not None and not (1 <= port <= 65535):
        return None
    return urlunsplit(SplitResult(mapped_scheme, parts.netloc, parts.path, parts.query, ""))


def _is_reachable_proxy(proxy_url: str, *, probe: Callable[[str, int], bool]) -> bool:
    try:
        parts = urlsplit(proxy_url)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return False
    if host in _LOOPBACK_HOSTS:
        if port is None:
            port = 443 if parts.scheme == "https" else 1080 if parts.scheme.startswith("socks") else 80
        return probe(host, port)
    return True


def merge_no_proxy(*values: str | None) -> str:
    merged: list[str] = ["127.0.0.1", "localhost", "::1"]
    seen = set(merged)
    for raw in values:
        if not raw:
            continue
        for token in raw.replace(";", ",").split(","):
            item = token.strip()
            if not item or any(ch.isspace() or ord(ch) < 32 for ch in item):
                continue
            key = item.lower()
            if key not in seen:
                seen.add(key)
                merged.append(item)
    return ",".join(merged)


def should_bypass_proxy(host: str, no_proxy: str) -> bool:
    target = host.strip().strip("[]").lower()
    if not target or not no_proxy:
        return False
    for raw in no_proxy.replace(";", ",").split(","):
        rule = raw.strip().lower()
        if not rule:
            continue
        if rule == "*":
            return True
        rule_host = rule.split(":", 1)[0].strip("[]") if rule.count(":") == 1 else rule.strip("[]")
        if rule_host.startswith("*."):
            if target.endswith(rule_host[1:]):
                return True
        elif rule_host.startswith("."):
            if target == rule_host[1:] or target.endswith(rule_host):
                return True
        elif target == rule_host or target.endswith(f".{rule_host}"):
            return True
    return False


def _assign_proxy_pair(target: dict[str, str], name: str, url: str) -> None:
    target[name.lower()] = url
    target[name.upper()] = url


def _read_os_system_proxies() -> Mapping[str, str]:
    for attr in ("getproxies_registry", "getproxies_macosx_sysconf"):
        reader = getattr(urllib.request, attr, None)
        if callable(reader):
            result = reader()
            if isinstance(result, Mapping):
                return result
    return {}


def resolve_cli_proxy_env(
    environ: Mapping[str, str] | None = None,
    *,
    system_proxies: Callable[[], Mapping[str, str]] = _read_os_system_proxies,
    probe: Callable[[str, int], bool] = _probe_tcp,
) -> tuple[dict[str, str], bool]:
    """Return ``(proxy_env, from_system_proxy)`` for CLI installer and release checks."""
    source = environ if environ is not None else os.environ
    existing_no_proxy = next((v for k, v in source.items() if k.lower() == "no_proxy" and v.strip()), None)

    explicit_override = next((v for k, v in source.items() if k.upper() == CLI_PROXY_ENV and v.strip()), "")
    if explicit_override:
        normalized = normalize_cli_proxy_url(explicit_override)
        if normalized:
            out: dict[str, str] = {}
            for key in _PROXY_KEYS:
                _assign_proxy_pair(out, key, normalized)
            no_proxy = merge_no_proxy(existing_no_proxy)
            _assign_proxy_pair(out, "no_proxy", no_proxy)
            return out, False

    ambient = {k: v for k, v in source.items() if k.lower() in _PROXY_KEYS and v.strip()}
    if ambient:
        out = dict(ambient)
        no_proxy = merge_no_proxy(existing_no_proxy)
        _assign_proxy_pair(out, "no_proxy", no_proxy)
        return out, False

    try:
        detected = dict(system_proxies())
    except Exception:
        detected = {}

    https_url = None
    http_url = None
    all_url = None
    for key, raw in detected.items():
        if not raw.strip():
            continue
        kind = key.lower()
        if kind == "https":
            url = normalize_cli_proxy_url(raw, default_scheme="http")
            if url and _is_reachable_proxy(url, probe=probe):
                https_url = url
        elif kind == "http":
            url = normalize_cli_proxy_url(raw, default_scheme="http")
            if url and _is_reachable_proxy(url, probe=probe):
                http_url = url
        elif kind in {"all", "socks", "socks5"}:
            candidate = raw.strip()
            if kind.startswith("socks") and candidate.lower().startswith("http://"):
                candidate = "socks5h://" + candidate[7:]
            default_scheme = "socks5h" if kind.startswith("socks") else "http"
            url = normalize_cli_proxy_url(candidate, default_scheme=default_scheme)
            if url and _is_reachable_proxy(url, probe=probe):
                all_url = url

    out = {}
    if http_url:
        _assign_proxy_pair(out, "http_proxy", http_url)
    if secure_proxy := https_url or http_url:
        _assign_proxy_pair(out, "https_proxy", secure_proxy)
    if all_url:
        _assign_proxy_pair(out, "all_proxy", all_url)
        if "https_proxy" not in out:
            _assign_proxy_pair(out, "https_proxy", all_url)
        if "http_proxy" not in out:
            _assign_proxy_pair(out, "http_proxy", all_url)
    if not out:
        return {}, False

    no_proxy = merge_no_proxy(existing_no_proxy, detected.get("no"))
    _assign_proxy_pair(out, "no_proxy", no_proxy)
    return out, True


__all__ = [
    "CLI_PROXY_ENV",
    "merge_no_proxy",
    "normalize_cli_proxy_url",
    "resolve_cli_proxy_env",
    "should_bypass_proxy",
]
