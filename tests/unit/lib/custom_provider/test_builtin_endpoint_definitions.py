"""随版声明式定义的装载闸门：随包分发的每份定义都过共享校验器，非法定义 import 期即失败。

遍历用例是随版定义的常驻回归：定义文件是代码的一部分，改坏了要在 CI 里当场暴露，而不是等某个
用户挑中该端点发起生成。前端的示例模板同样随版分发，故一并跨层纳入遍历（沿 i18n 一致性测试
读前端源码的先例）。
"""

import json
from pathlib import Path

import pytest

from arcreel_market_core.endpoint_definition import validate_definition
from lib.custom_provider.builtin_definitions import (
    BUILTIN_DEFINITIONS_DIR,
)
from lib.infra.validation_messages import default_translate

REPO_ROOT = Path(__file__).resolve().parents[4]
EXAMPLE_TEMPLATES_DIR = REPO_ROOT / "frontend" / "src" / "data" / "example-templates"


def _shipped_definition_files() -> list[Path]:
    """随包分发的全部定义：内置端点 + 前端示例模板。"""
    return sorted(BUILTIN_DEFINITIONS_DIR.glob("*.json")) + sorted(EXAMPLE_TEMPLATES_DIR.glob("*.json"))


@pytest.mark.parametrize("path", _shipped_definition_files(), ids=lambda p: p.name)
def test_shipped_definition_passes_the_shared_validator(path: Path):
    diagnostics = validate_definition(json.loads(path.read_text(encoding="utf-8")))
    assert diagnostics.valid, [issue.to_payload(default_translate) for issue in diagnostics.errors]
