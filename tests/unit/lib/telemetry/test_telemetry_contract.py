import re
from pathlib import Path
from typing import get_args

import pytest

from lib.telemetry import client
from lib.telemetry.client import EventName, _detect_locale
from lib.telemetry.config import detect_telemetry_env

pytestmark = pytest.mark.unit

_PRODUCT_EVENT_RE = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+")
_RESERVED_PREFIXES = ("web_", "docs_")
_MAX_EVENT_NAME_LEN = 48


def _event_literals() -> tuple[str, ...]:
    raw = EventName.__value__
    return tuple(str(item) for item in get_args(raw))


def test_all_product_events_satisfy_hub_structural_contract() -> None:
    events = (*_event_literals(), "desktop_boot")
    assert len(events) >= 16
    for name in events:
        assert len(name) <= _MAX_EVENT_NAME_LEN, name
        assert not name.startswith(_RESERVED_PREFIXES), name
        assert _PRODUCT_EVENT_RE.fullmatch(name), name


def test_every_declared_event_has_at_least_one_runtime_emitter() -> None:
    repo_root = Path(__file__).resolve().parents[4]
    sources = "\n".join(
        path.read_text(encoding="utf-8")
        for folder in ("lib", "server")
        for path in (repo_root / folder).rglob("*.py")
        if path.resolve() != Path(client.__file__).resolve()
    )
    client_source = Path(client.__file__).read_text(encoding="utf-8")
    combined = sources + "\n" + client_source.split("type Snapshot", 1)[1]
    for name in _event_literals():
        assert f'"{name}"' in combined or f"'{name}'" in combined, f"missing emitter for {name}"


def test_detect_telemetry_env_resolves_explicit_and_ci_signals() -> None:
    assert detect_telemetry_env({}) == "prod"
    assert detect_telemetry_env({"CI": "1"}) == "ci"
    assert detect_telemetry_env({"GITHUB_ACTIONS": "true"}) == "ci"
    assert detect_telemetry_env({"PYTEST_CURRENT_TEST": "x"}) == "ci"
    assert detect_telemetry_env({"NODE_ENV": "test"}) == "ci"
    assert detect_telemetry_env({"CI": "1", "ARCREEL_TELEMETRY_ENV": " QA "}) == "qa"
    assert detect_telemetry_env({"ARCREEL_TELEMETRY_ENV": "dev"}) == "dev"
    assert detect_telemetry_env({"ARCREEL_TELEMETRY_ENV": "invalid"}) == "prod"


def test_detect_locale_falls_back_from_c_locale_to_posix_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client.locale, "getlocale", lambda: ("C", "UTF-8"))
    assert _detect_locale({"LANG": "zh_CN.UTF-8"}) == "zh_CN"
    assert _detect_locale({"LC_ALL": "C.UTF-8", "LANG": "en_US.UTF-8@euro"}) == "en_US"
    assert _detect_locale({"LANG": "C"}) == "unknown"
