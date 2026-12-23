import os
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

DEFAULT_OFFICIAL_SERVICE_URL = "https://arc-reel.com"
OFFICIAL_SERVICE_URL_ENV = "ARCREEL_OFFICIAL_SERVICE_URL"
INSTANCE_HEADER = "X-ArcReel-Instance"

DO_NOT_TRACK_ENV = "DO_NOT_TRACK"
TELEMETRY_ENABLED_ENV = "ARCREEL_TELEMETRY_ENABLED"
TELEMETRY_FORCE_ENV = "ARCREEL_TELEMETRY_FORCE"
INSTANCE_ID_SEED_ENV = "ARCREEL_INSTANCE_ID_SEED"
_TRUE = {"1", "true", "yes"}
_DOCKER = Path("/.dockerenv").exists()


def official_service_url(env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    return env.get(OFFICIAL_SERVICE_URL_ENV, DEFAULT_OFFICIAL_SERVICE_URL).strip().rstrip("/")


def is_telemetry_enabled(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    if not official_service_url(env):
        return False
    if env.get(DO_NOT_TRACK_ENV, "").strip().lower() in _TRUE:
        return False
    if env.get(TELEMETRY_ENABLED_ENV, "").strip().lower() in {"0", "false", "no", "off"}:
        return False
    if env.get(TELEMETRY_FORCE_ENV, "").strip().lower() in _TRUE:
        return True
    return env.get("NODE_ENV") != "test" and not any(
        env.get(key) for key in ("CI", "GITHUB_ACTIONS", "PYTEST_VERSION", "PYTEST_CURRENT_TEST", "VITEST")
    )


def detect_runtime_mode(env: Mapping[str, str] | None = None) -> Literal["desktop_local", "docker", "server"]:
    env = os.environ if env is None else env
    if env.get("ARCREEL_DESKTOP_RUNTIME") == "1":
        return "desktop_local"
    return "docker" if env.get("ARCREEL_CONTAINER") == "1" or _DOCKER else "server"
