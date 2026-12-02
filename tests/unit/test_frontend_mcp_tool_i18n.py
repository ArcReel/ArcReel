"""Cross-check that every backend ArcReel MCP tool has a frontend display name and summary format.

The single source of truth is :data:`ARCREEL_MCP_TOOL_IDS` in
``server/agent_toolset/toolset.py``. The frontend renders each
``mcp__arcreel__<id>`` tool chip by looking up ``tool_name_<id>`` in the
``dashboard`` i18n namespace; if a backend tool ships without a corresponding
``tool_name_<id>`` key in any supported locale, the chip falls back to the raw upper-cased
tool name. This test fails CI in that case so the gap is caught at PR time.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from server.agent_toolset.toolset import ARCREEL_MCP_TOOL_IDS

REPO_ROOT = Path(__file__).resolve().parents[2]
I18N_DIR = REPO_ROOT / "frontend/src/i18n"
DASHBOARD_TS = "frontend/src/i18n/{locale}/dashboard.ts"
LOCALES = tuple(sorted(path.name for path in I18N_DIR.iterdir() if path.is_dir()))
assert LOCALES, f"未在 {I18N_DIR} 下发现任何语种目录"

_KEY_RE = re.compile(r"""['"](tool_name_[a-z0-9_]+)['"]\s*:""")


def _load_tool_name_keys(locale: str) -> set[str]:
    path = REPO_ROOT / DASHBOARD_TS.format(locale=locale)
    text = path.read_text(encoding="utf-8")
    return set(_KEY_RE.findall(text))


@pytest.mark.parametrize("locale", LOCALES)
def test_every_backend_tool_has_frontend_display_name(locale: str) -> None:
    keys = _load_tool_name_keys(locale)
    expected = {f"tool_name_{tid}" for tid in ARCREEL_MCP_TOOL_IDS}
    missing = expected - keys
    assert not missing, (
        f"frontend/src/i18n/{locale}/dashboard.ts 缺少 MCP tool 显示名翻译: {sorted(missing)}。"
        f" 单一真相源在 server/agent_toolset/toolset.py 的 ARCREEL_MCP_TOOL_IDS。"
    )


def test_no_orphan_tool_name_keys_in_any_locale() -> None:
    """Frontend tool_name_* keys 必须都对应 backend tool id —— 防止过时翻译堆积。"""
    expected = {f"tool_name_{tid}" for tid in ARCREEL_MCP_TOOL_IDS}
    for locale in LOCALES:
        keys = _load_tool_name_keys(locale)
        orphans = keys - expected
        assert not orphans, (
            f"frontend/src/i18n/{locale}/dashboard.ts 存在与 backend 不匹配的 tool_name_* key: "
            f"{sorted(orphans)}。请删除或更新 backend ARCREEL_MCP_TOOL_IDS。"
        )


SUMMARIES_TS = "frontend/src/components/copilot/chat/arcreel-tool-summaries.ts"
_SUMMARY_KEY_RE = re.compile(r"^  ([a-z0-9_]+):", re.MULTILINE)


def test_every_backend_tool_has_frontend_summary_format() -> None:
    """工序行的一句摘要按工具 id 登记，缺漏时界面退回截断的参数原文，多余的条目是过时格式。"""
    text = (REPO_ROOT / SUMMARIES_TS).read_text(encoding="utf-8")
    keys = set(_SUMMARY_KEY_RE.findall(text))
    expected = set(ARCREEL_MCP_TOOL_IDS)
    assert keys == expected, (
        f"{SUMMARIES_TS} 的 ARCREEL_TOOL_SUMMARIES 与 ARCREEL_MCP_TOOL_IDS 不一致："
        f"缺少 {sorted(expected - keys)}，多余 {sorted(keys - expected)}。"
    )
