"""Cross-check that every user-invocable agent skill has frontend display name & description.

The single source of truth is the set of ``SKILL.md`` files under
``agent_runtime_profile/.claude/skills/`` whose YAML frontmatter declares
``user-invocable: true`` (the default when the field is absent). The frontend
renders each skill via i18n ``dashboard:skill_name_<id>`` and
``dashboard:skill_desc_<id>`` where the id is the skill directory name with
``-`` replaced by ``_``.

Supported locales come from the production frontend language registry.
If a backend skill ships without corresponding translations in any supported
locale, this test fails CI so the gap is caught at PR time.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from lib.agent.profile_frontmatter import parse_profile_metadata
from lib.agent.profile_manifest import VALID_CONTENT_MODES
from lib.i18n import SUPPORTED_LOCALES

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = REPO_ROOT / "agent_runtime_profile" / ".claude" / "skills"
I18N_ROOT = REPO_ROOT / "frontend" / "src" / "i18n"
DASHBOARD_TS = "frontend/src/i18n/{locale}/dashboard.ts"
registry = re.search(
    r"export const SUPPORTED_LANGUAGES\s*=\s*(\[[^\]]*\])",
    (I18N_ROOT / "index.ts").read_text(encoding="utf-8"),
)
assert registry, "frontend SUPPORTED_LANGUAGES registry missing"
LOCALES = ast.literal_eval(registry.group(1))

_SKILL_NAME_KEY_RE = re.compile(r"""['"](skill_name_[a-z0-9_]+)['"]\s*:""")
_SKILL_DESC_KEY_RE = re.compile(r"""['"](skill_desc_[a-z0-9_]+)['"]\s*:""")


def _is_user_invocable(skill_md: Path) -> bool:
    return parse_profile_metadata(skill_md).user_invocable


def _find_skill_md(skill_dir: Path) -> Path | None:
    """优先 SKILL.md；否则任一 SKILL.<mode>.md 变体。

    双变体同时存在时，要求所有变体的 user-invocable 状态一致——否则若一份
    user-invocable=true 另一份 false，前端只会显示其中一份的翻译 key，CI 校验
    会漏掉这种漂移。校验失败直接 raise，让回归用例显式 fail。
    """
    common = skill_dir / "SKILL.md"
    if common.is_file():
        return common
    variants = [skill_dir / f"SKILL.{mode}.md" for mode in sorted(VALID_CONTENT_MODES)]
    existing = [v for v in variants if v.is_file()]
    if not existing:
        return None
    states = {v.name: _is_user_invocable(v) for v in existing}
    if len(set(states.values())) > 1:
        raise AssertionError(
            f"skill {skill_dir.name} 各 mode 变体的 user-invocable 不一致: {states}; "
            "请保证所有 SKILL.<mode>.md frontmatter 的 user-invocable 字段相同"
        )
    return existing[0]


def _user_invocable_skill_ids() -> set[str]:
    if not SKILLS_ROOT.is_dir():
        return set()
    ids: set[str] = set()
    for skill_dir in sorted(SKILLS_ROOT.iterdir()):
        if not skill_dir.is_dir():
            continue
        skill_md = _find_skill_md(skill_dir)
        if skill_md is None:
            continue
        if _is_user_invocable(skill_md):
            ids.add(skill_dir.name.replace("-", "_"))
    return ids


def _load_skill_keys(locale: str, pattern: re.Pattern[str]) -> set[str]:
    path = REPO_ROOT / DASHBOARD_TS.format(locale=locale)
    assert path.is_file(), f"Missing supported locale dashboard: {path}"
    text = path.read_text(encoding="utf-8")
    return set(pattern.findall(text))


def test_user_invocable_uses_shared_yaml_boolean_parser(tmp_path: Path) -> None:
    skill = tmp_path / "SKILL.md"
    skill.write_text(
        "---\nname: hidden\ndescription: Hidden skill\nuser-invocable: off\n---\n",
        encoding="utf-8",
    )

    assert _is_user_invocable(skill) is False


def test_supported_locales_discovered() -> None:
    assert set(LOCALES) == set(SUPPORTED_LOCALES)


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize(
    ("prefix", "pattern"),
    [
        ("skill_name_", _SKILL_NAME_KEY_RE),
        ("skill_desc_", _SKILL_DESC_KEY_RE),
    ],
)
def test_every_user_invocable_skill_has_frontend_i18n(
    locale: str,
    prefix: str,
    pattern: re.Pattern[str],
) -> None:
    skill_ids = _user_invocable_skill_ids()
    assert skill_ids, "未发现任何 user-invocable skill；检查 agent_runtime_profile/.claude/skills/"

    keys = _load_skill_keys(locale, pattern)
    expected = {f"{prefix}{sid}" for sid in skill_ids}
    missing = expected - keys
    assert not missing, (
        f"frontend/src/i18n/{locale}/dashboard.ts 缺少 {prefix}* 翻译: {sorted(missing)}。"
        f" 单一真相源在 agent_runtime_profile/.claude/skills/*/SKILL.md（user-invocable: true）。"
    )


@pytest.mark.parametrize(
    ("prefix", "pattern"),
    [
        ("skill_name_", _SKILL_NAME_KEY_RE),
        ("skill_desc_", _SKILL_DESC_KEY_RE),
    ],
)
def test_no_orphan_skill_keys_in_any_locale(prefix: str, pattern: re.Pattern[str]) -> None:
    """Frontend skill_name_* / skill_desc_* keys 必须都对应 user-invocable SKILL.md。"""
    skill_ids = _user_invocable_skill_ids()
    expected = {f"{prefix}{sid}" for sid in skill_ids}
    for locale in LOCALES:
        keys = _load_skill_keys(locale, pattern)
        orphans = keys - expected
        assert not orphans, (
            f"frontend/src/i18n/{locale}/dashboard.ts 存在与 SKILL.md 不匹配的 {prefix}* key: "
            f"{sorted(orphans)}。请删除或恢复对应 SKILL.md 的 user-invocable 状态。"
        )
