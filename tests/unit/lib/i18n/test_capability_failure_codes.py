"""校验能力失败错误码与多语模板的一致性。"""

import ast
import unicodedata
from pathlib import Path

from lib.generation.task_failure import CAPABILITY_FAILURE_CODES
from lib.i18n import DEFAULT_LOCALE, MESSAGES

_REPO_ROOT = Path(__file__).resolve().parents[4]
_CAPABILITY_ERRORS = frozenset({"ImageCapabilityError", "VideoCapabilityError", "ReferencePayloadFloorError"})


def test_capability_failure_codes_have_messages() -> None:
    assert MESSAGES[DEFAULT_LOCALE].keys() >= CAPABILITY_FAILURE_CODES


def test_capability_error_literal_codes_are_registered() -> None:
    unregistered: list[str] = []
    for root_name in ("lib", "server"):
        for path in sorted((_REPO_ROOT / root_name).rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            # Python normalizes identifiers to NFKC before creating AST nodes.
            normalized = unicodedata.normalize("NFKC", source)
            if not any(name in normalized for name in _CAPABILITY_ERRORS):
                continue
            tree = ast.parse(source, filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
                if name not in _CAPABILITY_ERRORS:
                    continue
                code_node = (
                    node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == "code"), None)
                )
                if (
                    isinstance(code_node, ast.Constant)
                    and isinstance(code_node.value, str)
                    and code_node.value not in CAPABILITY_FAILURE_CODES
                ):
                    rel = path.relative_to(_REPO_ROOT)
                    unregistered.append(f"{rel}:{node.lineno} {name}({code_node.value!r})")
    assert unregistered == [], "发现未登记进 CAPABILITY_FAILURE_CODES 的能力错误码:\n" + "\n".join(unregistered)
