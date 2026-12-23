"""Forward only callbacks belonging to the CLI's active loopback listener."""

from urllib.parse import parse_qs, urlparse

import httpx2

from lib.infra.httpx_shared import default_ssl_context


def _extract_oauth_callback_expectation(authorize_url: str) -> tuple[int | None, str | None, str | None]:
    """从 OAuth 授权 URL 提取当前登录流程绑定的本机回调端口、路径与 state。"""
    try:
        parsed = urlparse(authorize_url)
        query = parse_qs(parsed.query)
    except ValueError:
        return None, None, None
    port: int | None = None
    path: str | None = None
    redirect_values = query.get("redirect_uri") or []
    if redirect_values:
        try:
            redirect = urlparse(redirect_values[0])
            if (
                redirect.scheme in ("http", "https")
                and redirect.hostname in ("localhost", "127.0.0.1")
                and redirect.port is not None
            ):
                port = redirect.port
                path = redirect.path or "/"
        except ValueError:
            port = None
            path = None
    state_values = query.get("state") or []
    oauth_state = state_values[0].strip() if state_values and state_values[0].strip() else None
    return port, path, oauth_state


def has_loopback_callback(authorize_url: str | None) -> bool:
    port, path, _ = _extract_oauth_callback_expectation(authorize_url or "")
    return port is not None and path is not None


class OAuthCallbackForwardError(RuntimeError):
    def __init__(self, reason: str, *, status_code: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status_code = status_code


async def forward_callback(authorize_url: str | None, callback_url: str) -> None:
    expected_port, expected_path, expected_state = _extract_oauth_callback_expectation(authorize_url or "")
    if expected_port is None or expected_path is None:
        raise ValueError("OAuth login session does not expose a local callback listener")
    parsed = urlparse(callback_url.strip())
    if parsed.scheme not in ("http", "https") or parsed.hostname not in ("localhost", "127.0.0.1"):
        raise ValueError("callback_url must target localhost / 127.0.0.1")
    if parsed.port != expected_port:
        raise ValueError("callback_url port does not match active OAuth login listener")
    if (parsed.path or "/") != expected_path:
        raise ValueError("callback_url path does not match active OAuth login listener")
    if expected_state is not None:
        submitted_states = parse_qs(parsed.query).get("state") or []
        if submitted_states != [expected_state]:
            raise ValueError("callback_url state does not match active OAuth login")
    local_url = f"http://127.0.0.1:{expected_port}{expected_path}"
    if parsed.query:
        local_url = f"{local_url}?{parsed.query}"
    async with httpx2.AsyncClient(
        timeout=10.0,
        follow_redirects=False,
        trust_env=False,
        verify=default_ssl_context(trust_env=False),
    ) as client:
        try:
            response = await client.get(local_url)
        except (httpx2.HTTPError, OSError) as exc:
            raise OAuthCallbackForwardError(f"local OAuth callback failed ({type(exc).__name__})") from exc
        if response.status_code >= 400:
            raise OAuthCallbackForwardError(
                f"local OAuth callback returned HTTP {response.status_code}", status_code=response.status_code
            )
