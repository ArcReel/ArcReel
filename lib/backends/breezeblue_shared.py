"""BreezeBlue 内置连接、代理与只读探针共用的连接参数。"""

BREEZEBLUE_BASE_URL = "https://api.breeze.blue"


def breezeblue_base_url(configured: str | None) -> str:
    root = (configured or "").strip().rstrip("/") or BREEZEBLUE_BASE_URL
    return root.removesuffix("/v1") + "/v1"


def breezeblue_headers(api_key: str | None) -> dict[str, str]:
    if not api_key or not api_key.strip():
        raise ValueError("请到系统配置页填写 BreezeBlue API Key")
    return {"xi-api-key": api_key.strip()}
