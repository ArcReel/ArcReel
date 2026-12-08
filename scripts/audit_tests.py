#!/usr/bin/env python3
"""静态审计测试目录的确定性结构护栏（stdlib-only，只用 `ast` 与 `tokenize`）。

零基线结构护栏：PARSE-FAIL、CONFTEST-IMPORT、FIXTURE-OVERRIDE、CONFTEST-SHADOW、
NAME-SPLIT、FE-TESTS-DIR。

只减不增红线（Wave 2 #4413 存量登记于 `scripts/audit_tests_baseline.json`）：
- PRIVATE-PATCH：拦截 patch / patch.object / monkeypatch.setattr|delattr 私有符号（含实例级私有属性与别名导入）
- INTEG-CORE-MOCK：`tests/integration/` 禁止 mock 核心业务协作者（含 MagicMock(spec=...)、类型注解 fixture
  实例与非真实实例的 getter 打桩）；存储/外部 IO 边界定向故障注入可用真实注释
  `# audit-tests: io-fault-injection -- <理由>` 显式豁免（仅放行抛错/故障注入，不放行成功替身）
- BASELINE-STALE：基线条目已修复或计数下降时必须同步删减
"""

import argparse
import ast
import io
import json
import re
import sys
import tokenize
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

DEFAULT_TESTS_DIRS = ("tests", "packages/arcreel-market-core/tests", "packages/arcreel-catalog-core/tests")
DEFAULT_BASELINE_FILE = "scripts/audit_tests_baseline.json"
PRODUCTION_PREFIXES = ("lib.", "server.", "arcreel_market_core.", "arcreel_catalog_core.")
PATCH_FUNCS = frozenset({"patch", "mock.patch", "unittest.mock.patch", "mocker.patch"})
PATCH_OBJECT_FUNCS = frozenset(f"{prefix}.object" for prefix in PATCH_FUNCS)
MONKEYPATCH_SETTERS = frozenset({"setattr", "delattr"})
MOCK_FACTORIES = frozenset(
    {"MagicMock", "AsyncMock", "Mock", "NonCallableMock", "NonCallableMagicMock", "create_autospec"}
)
FAKE_NAME_MARKERS = ("fake", "mock", "stub", "dummy")
CORE_BUSINESS_COLLABORATORS = frozenset(
    {
        "ProjectManager",
        "MediaGenerator",
        "VersionManager",
        "ArtifactManifest",
        "ProjectArtifactManifestAdapter",
        "GridManager",
        "GenerationQueue",
        "ConfigResolver",
        "ConfigService",
        "AssistantService",
    }
)
CORE_SINGLETON_GETTERS = frozenset({"get_project_manager", "get_generation_queue"})
IO_BOUNDARY_METHOD_TOKENS = frozenset(
    {
        "acquire",
        "close",
        "commit",
        "copy",
        "create",
        "delete",
        "detach",
        "download",
        "export",
        "extract",
        "fetch",
        "flush",
        "import",
        "inspect",
        "load",
        "mkdir",
        "open",
        "put",
        "read",
        "register",
        "release",
        "remove",
        "rename",
        "replace",
        "restore",
        "save",
        "sync",
        "unlink",
        "upload",
        "write",
    }
)
BASELINE_ELIGIBLE_RULES = frozenset({"PRIVATE-PATCH", "INTEG-CORE-MOCK"})
SPLIT_SUFFIX_RE = re.compile(r"_(more|full|coverage|extra|additional)$")
IO_FAULT_EXEMPT_RE = re.compile(r"#\s*audit-tests:\s*io-fault-injection\s*--\s*\S")
FRONTEND_TESTS_DIR = "__tests__"
FRONTEND_TEST_MARKER = "test"


@dataclass(frozen=True, slots=True)
class Violation:
    rule: str
    path: str
    line: int
    guidance: str
    target: str = ""


def dotted(node: ast.expr | None) -> str | None:
    """把 Name / Attribute 链还原成点分字符串。"""
    if node is None:
        return None
    parts: list[str] = []
    cur: ast.expr = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None


def const_str(node: ast.expr | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def call_name(node: ast.Call) -> str | None:
    return dotted(node.func)


def alias_map_from(node: ast.AST) -> dict[str, str]:
    """收集节点子树内的 import 别名映射（局部名 → 完整模块/符号路径）。"""
    aliases: dict[str, str] = {}
    for sub in ast.walk(node):
        if isinstance(sub, ast.Import):
            for alias in sub.names:
                aliases[alias.asname or alias.name] = alias.name
        elif isinstance(sub, ast.ImportFrom) and sub.module:
            for alias in sub.names:
                if alias.name != "*":
                    aliases[alias.asname or alias.name] = f"{sub.module}.{alias.name}"
    return aliases


def _top_level_aliases(tree: ast.Module) -> dict[str, str]:
    """仅按模块词法作用域收集导入别名，不跨入函数或类体（避免无关函数内局部 import 污染模块绑定）。"""
    aliases: dict[str, str] = {}

    def _visit(stmts: Sequence[ast.stmt]) -> None:
        for stmt in stmts:
            if isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    aliases[alias.asname or alias.name] = alias.name
            elif isinstance(stmt, ast.ImportFrom) and stmt.module:
                for alias in stmt.names:
                    if alias.name != "*":
                        aliases[alias.asname or alias.name] = f"{stmt.module}.{alias.name}"
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            else:
                for attr in ("body", "orelse", "finalbody"):
                    sub = getattr(stmt, attr, None)
                    if isinstance(sub, list):
                        _visit(sub)
                if isinstance(stmt, ast.Try):
                    for handler in stmt.handlers:
                        _visit(handler.body)

    _visit(tree.body)
    return aliases


def _resolve_target(target: str, module_aliases: dict[str, str], local_aliases: dict[str, str]) -> str:
    head, sep, tail = target.partition(".")
    base = local_aliases.get(head) or module_aliases.get(head)
    return f"{base}{sep}{tail}" if base is not None else target


def _is_private_attr(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


def _io_fault_comment_lines(text: str) -> frozenset[int]:
    """仅从真实 Python 注释 token 收集 IO 故障注入豁免行号，忽略字符串字面量。"""
    lines: set[int] = set()
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT and IO_FAULT_EXEMPT_RE.search(tok.string):
                lines.add(tok.start[0])
    except tokenize.TokenError, IndentationError:
        return frozenset()
    return frozenset(lines)


def _module_level_fixtures(tree: ast.Module) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            name = dotted(dec.func if isinstance(dec, ast.Call) else dec)
            if not (name and name.split(".")[-1] == "fixture"):
                continue
            fixture_name = node.name
            if isinstance(dec, ast.Call):
                for kw in dec.keywords:
                    if kw.arg == "name" and (literal := const_str(kw.value)):
                        fixture_name = literal
            out.append((fixture_name, node.lineno))
            break
    return out


def _conftest_import_lines(tree: ast.Module) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.extend((node.lineno, alias.name) for alias in node.names if alias.name.split(".")[-1] == "conftest")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module.split(".")[-1] == "conftest":
                out.append((node.lineno, module))
            else:
                out.extend(
                    (node.lineno, f"{module}.conftest" if module else "conftest")
                    for alias in node.names
                    if alias.name == "conftest"
                )
    return out


def _scan_shared_facilities(root: Path, parsed: Sequence[tuple[Path, ast.Module]]) -> list[Violation]:
    conftest_fixtures: dict[Path, dict[str, int]] = {}
    test_fixtures: dict[Path, list[tuple[str, int]]] = {}
    findings: list[Violation] = []

    for path, tree in sorted(parsed, key=lambda item: item[0]):
        rel = path.relative_to(root).as_posix()
        for lineno, module in _conftest_import_lines(tree):
            findings.append(
                Violation("CONFTEST-IMPORT", rel, lineno, f"import 了 {module}；conftest 只放 fixture 与收集期钩子")
            )
        fixtures = _module_level_fixtures(tree)
        if path.name == "conftest.py":
            conftest_fixtures[path.parent] = dict(fixtures)
        else:
            test_fixtures[path] = fixtures

    def _check_shadow(owner_rel: str, fixtures: Sequence[tuple[str, int]], ancestors: list[Path], rule: str) -> None:
        for name, line in fixtures:
            for anc in ancestors:
                if name in conftest_fixtures[anc]:
                    anc_rel = (anc / "conftest.py").relative_to(root).as_posix()
                    findings.append(
                        Violation(rule, owner_rel, line, f"fixture `{name}` 与祖先 {anc_rel} 同名；复用或改名")
                    )
                    break

    for path, fixtures in sorted(test_fixtures.items()):
        ancestors = sorted(
            (d for d in conftest_fixtures if d == path.parent or d in path.parents),
            key=lambda d: len(d.parts),
            reverse=True,
        )
        _check_shadow(path.relative_to(root).as_posix(), fixtures, ancestors, "FIXTURE-OVERRIDE")

    for cdir, cfixtures in sorted(conftest_fixtures.items()):
        ancestors = sorted(
            (d for d in conftest_fixtures if d in cdir.parents), key=lambda d: len(d.parts), reverse=True
        )
        _check_shadow(
            (cdir / "conftest.py").relative_to(root).as_posix(),
            sorted(cfixtures.items()),
            ancestors,
            "CONFTEST-SHADOW",
        )
    return findings


def _monkeypatch_context_aliases(tree: ast.Module) -> dict[str, list[tuple[int, int]]]:
    aliases: dict[str, list[tuple[int, int]]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.With, ast.AsyncWith)):
            continue
        for item in node.items:
            opener = item.context_expr
            name = call_name(opener) if isinstance(opener, ast.Call) else None
            receiver, _, method = (name or "").rpartition(".")
            if (
                method == "context"
                and ("monkeypatch" in receiver or receiver in ("MonkeyPatch", "pytest.MonkeyPatch"))
                and isinstance(item.optional_vars, ast.Name)
            ):
                aliases.setdefault(item.optional_vars.id, []).append((node.lineno, node.end_lineno or node.lineno))
    return aliases


def _kw_arg(node: ast.Call, name: str) -> ast.expr | None:
    return next((kw.value for kw in node.keywords if kw.arg == name), None)


def _extract_patch_call(
    node: ast.Call,
    mp_aliases: dict[str, list[tuple[int, int]]],
    module_aliases: dict[str, str],
    local_aliases: dict[str, str],
) -> tuple[str, str | None, ast.expr | None, bool, bool] | None:
    """提取 patch 调用，返回 (raw_target, explicit_attr, receiver_expr, is_unittest_patch, is_patch_object)。"""
    raw_name = call_name(node)
    if raw_name is None:
        return None
    resolved_name = _resolve_target(raw_name, module_aliases, local_aliases)
    if resolved_name in PATCH_OBJECT_FUNCS:
        receiver_expr = node.args[0] if node.args else _kw_arg(node, "target")
        attr = const_str(node.args[1] if len(node.args) >= 2 else _kw_arg(node, "attribute"))
        if receiver_expr is None or not attr:
            return None
        return f"{dotted(receiver_expr) or ast.unparse(receiver_expr)}.{attr}", attr, receiver_expr, True, True
    if resolved_name in PATCH_FUNCS:
        literal = const_str(node.args[0] if node.args else _kw_arg(node, "target"))
        return (literal, None, None, True, False) if literal else None
    receiver, _, method = raw_name.rpartition(".")
    in_alias = any(start <= node.lineno <= end for start, end in mp_aliases.get(receiver, ()))
    if method in MONKEYPATCH_SETTERS and ("monkeypatch" in receiver or in_alias):
        target_expr = node.args[0] if node.args else _kw_arg(node, "target")
        if target_expr is None:
            return None
        if (literal := const_str(target_expr)) is not None:
            return literal, None, None, False, False
        attr = const_str(node.args[1] if len(node.args) >= 2 else _kw_arg(node, "name"))
        if not attr:
            return None
        return f"{dotted(target_expr) or ast.unparse(target_expr)}.{attr}", attr, target_expr, False, False
    return None


def _core_class_from_expr(
    expr: ast.expr | None, module_aliases: dict[str, str], local_aliases: dict[str, str]
) -> str | None:
    if expr is None:
        return None
    for sub in ast.walk(expr):
        if isinstance(sub, (ast.Name, ast.Attribute)):
            raw = dotted(sub)
            if raw:
                resolved = _resolve_target(raw, module_aliases, local_aliases)
                leaf = resolved.split(".")[-1]
                if leaf in CORE_BUSINESS_COLLABORATORS:
                    return leaf
    return None


def _mock_factory_core_target(
    node: ast.Call, module_aliases: dict[str, str], local_aliases: dict[str, str]
) -> str | None:
    """识别 `MagicMock(spec=ConfigService)` / `create_autospec(ProjectManager)` 等直接核心 mock 构造。"""
    raw_name = call_name(node)
    if raw_name is None:
        return None
    resolved = _resolve_target(raw_name, module_aliases, local_aliases)
    leaf = resolved.split(".")[-1]
    if leaf not in MOCK_FACTORIES:
        return None
    spec_exprs = [kw.value for kw in node.keywords if kw.arg in {"spec", "spec_set"}]
    if leaf == "create_autospec" and node.args:
        spec_exprs.append(node.args[0])
    for expr in spec_exprs:
        cls_name = _core_class_from_expr(expr, module_aliases, local_aliases)
        if cls_name is not None:
            return f"{leaf}({cls_name})"
    return None


def _patch_replacement_expr(node: ast.Call, *, is_unittest_patch: bool, is_patch_object: bool) -> ast.expr | None:
    if is_unittest_patch:
        for key in ("new", "return_value", "side_effect"):
            if (val := _kw_arg(node, key)) is not None:
                return val
        pos = 2 if is_patch_object else 1
        return node.args[pos] if len(node.args) > pos else None
    if (val := _kw_arg(node, "value")) is not None:
        return val
    if node.args and const_str(node.args[0]) is not None:
        return node.args[1] if len(node.args) >= 2 else None
    return node.args[2] if len(node.args) >= 3 else None


def _is_mock_expr(expr: ast.expr, module_aliases: dict[str, str], local_aliases: dict[str, str]) -> bool:
    if isinstance(expr, (ast.Constant, ast.Dict, ast.List, ast.Tuple, ast.Set)):
        return True
    if isinstance(expr, ast.Call):
        callee = dotted(expr.func) or ""
        leaf = _resolve_target(callee, module_aliases, local_aliases).split(".")[-1]
        return (
            leaf in MOCK_FACTORIES
            or leaf == "SimpleNamespace"
            or any(marker in leaf.lower() for marker in FAKE_NAME_MARKERS)
        )
    return False


def _local_mock_vars(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    module_aliases: dict[str, str],
    local_aliases: dict[str, str],
) -> frozenset[str]:
    names: set[str] = set()
    for sub in ast.walk(fn):
        if isinstance(sub, ast.Assign) and _is_mock_expr(sub.value, module_aliases, local_aliases):
            for target in sub.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        elif (
            isinstance(sub, ast.AnnAssign)
            and isinstance(sub.target, ast.Name)
            and sub.value is not None
            and _is_mock_expr(sub.value, module_aliases, local_aliases)
        ):
            names.add(sub.target.id)
    return frozenset(names)


def _is_mocked_getter_replacement(
    node: ast.Call,
    *,
    is_unittest_patch: bool,
    is_patch_object: bool,
    core_vars: dict[str, str],
    mock_vars: frozenset[str],
    module_aliases: dict[str, str],
    local_aliases: dict[str, str],
) -> bool:
    """区分真实核心实例注入（如 `lambda: pm`）与 mock/fake/字面量替身（如 `return_value={}` 或先赋值的 mock）。"""
    for sub in ast.walk(node):
        if isinstance(sub, (ast.Name, ast.Attribute)):
            raw = dotted(sub)
            if raw:
                leaf = _resolve_target(raw, module_aliases, local_aliases).split(".")[-1]
                if leaf in MOCK_FACTORIES or leaf == "SimpleNamespace":
                    return True
    repl = _patch_replacement_expr(node, is_unittest_patch=is_unittest_patch, is_patch_object=is_patch_object)
    if repl is None:
        return is_unittest_patch
    expr = repl.body if isinstance(repl, ast.Lambda) else repl
    if isinstance(expr, (ast.Constant, ast.Dict, ast.List, ast.Tuple, ast.Set)):
        return True
    if isinstance(expr, ast.Call):
        callee = dotted(expr.func) or ""
        leaf = _resolve_target(callee, module_aliases, local_aliases).split(".")[-1]
        return leaf not in CORE_BUSINESS_COLLABORATORS
    if isinstance(expr, ast.Name):
        if expr.id in core_vars:
            return False
        if expr.id in mock_vars:
            return True
        lowered = expr.id.lower()
        return expr.id.startswith("_") or any(marker in lowered for marker in FAKE_NAME_MARKERS)
    return False


def _raising_func_names(tree: ast.AST) -> frozenset[str]:
    names: set[str] = set()
    for sub in ast.walk(tree):
        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
            isinstance(inner, ast.Raise) for inner in ast.walk(sub)
        ):
            names.add(sub.name)
    return frozenset(names)


def _is_error_expr(expr: ast.expr, raising_funcs: frozenset[str]) -> bool:
    if isinstance(expr, ast.Name):
        return expr.id in raising_funcs or expr.id.endswith(("Error", "Exception"))
    if isinstance(expr, ast.Call):
        callee = (dotted(expr.func) or "").split(".")[-1]
        return callee.endswith(("Error", "Exception")) or callee in raising_funcs
    return False


def _is_io_boundary_target(resolved: str, explicit_attr: str | None) -> bool:
    leaf = explicit_attr or resolved.rsplit(".", 1)[-1]
    tokens = {part.lower() for part in leaf.split("_") if part}
    return bool(tokens & IO_BOUNDARY_METHOD_TOKENS)


def _is_fault_injecting_patch(
    node: ast.Call,
    *,
    is_unittest_patch: bool,
    is_patch_object: bool,
    raising_funcs: frozenset[str],
) -> bool:
    """确认 IO 豁免确实在注入故障/异常，而非用注释掩盖普通成功返回值替身或无异常序列。"""
    if is_unittest_patch:
        side_effect = _kw_arg(node, "side_effect")
        if side_effect is not None:
            if _is_error_expr(side_effect, raising_funcs):
                return True
            if isinstance(side_effect, (ast.List, ast.Tuple)):
                return any(_is_error_expr(elt, raising_funcs) for elt in side_effect.elts)
            if isinstance(side_effect, ast.Lambda):
                return any(
                    isinstance(sub, ast.Call)
                    and (
                        (dotted(sub.func) or "").split(".")[-1] in raising_funcs
                        or (isinstance(sub.func, ast.Attribute) and sub.func.attr == "throw")
                    )
                    for sub in ast.walk(side_effect.body)
                )
            return False
        if _kw_arg(node, "return_value") is not None:
            return False
    repl = _patch_replacement_expr(node, is_unittest_patch=is_unittest_patch, is_patch_object=is_patch_object)
    if repl is None or isinstance(repl, (ast.Constant, ast.Dict, ast.List, ast.Tuple, ast.Set)):
        return False
    if _is_error_expr(repl, raising_funcs):
        return True
    if isinstance(repl, ast.Lambda):
        for sub in ast.walk(repl.body):
            if not isinstance(sub, ast.Call):
                continue
            if (dotted(sub.func) or "").split(".")[-1] in raising_funcs:
                return True
            if isinstance(sub.func, ast.Attribute) and sub.func.attr == "throw":
                return True
        return False
    return False


def _has_valid_io_fault_exemption(
    comment_lines: frozenset[int],
    node: ast.Call,
    *,
    resolved: str,
    explicit_attr: str | None,
    is_unittest_patch: bool,
    is_patch_object: bool,
    raising_funcs: frozenset[str],
) -> bool:
    end = node.end_lineno or node.lineno
    if not any(ln in comment_lines for ln in range(node.lineno, end + 1)):
        return False
    if not _is_io_boundary_target(resolved, explicit_attr):
        return False
    return _is_fault_injecting_patch(
        node,
        is_unittest_patch=is_unittest_patch,
        is_patch_object=is_patch_object,
        raising_funcs=raising_funcs,
    )


def _local_core_instances(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    module_aliases: dict[str, str],
    local_aliases: dict[str, str],
) -> dict[str, str]:
    var_types: dict[str, str] = {}
    for arg in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs):
        cls_name = _core_class_from_expr(arg.annotation, module_aliases, local_aliases)
        if cls_name is not None:
            var_types[arg.arg] = cls_name
    for sub in ast.walk(fn):
        if isinstance(sub, ast.Assign) and isinstance(sub.value, ast.Call):
            cls_name = _core_class_from_expr(sub.value.func, module_aliases, local_aliases)
            if cls_name is not None:
                for target in sub.targets:
                    if isinstance(target, ast.Name):
                        var_types[target.id] = cls_name
        elif isinstance(sub, ast.AnnAssign) and isinstance(sub.target, ast.Name):
            cls_name = _core_class_from_expr(sub.annotation, module_aliases, local_aliases)
            if cls_name is None and isinstance(sub.value, ast.Call):
                cls_name = _core_class_from_expr(sub.value.func, module_aliases, local_aliases)
            if cls_name is not None:
                var_types[sub.target.id] = cls_name
    return var_types


def _scan_patches(rel: str, tree: ast.Module, text: str, *, is_integration: bool) -> list[Violation]:
    module_aliases = _top_level_aliases(tree)
    mp_aliases = _monkeypatch_context_aliases(tree)
    comment_lines = _io_fault_comment_lines(text) if is_integration else frozenset()
    raising_funcs = _raising_func_names(tree) if is_integration else frozenset()
    enclosing_aliases: dict[int, dict[str, str]] = {}
    enclosing_core_vars: dict[int, dict[str, str]] = {}
    enclosing_mock_vars: dict[int, frozenset[str]] = {}

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            local_aliases = alias_map_from(node)
            core_vars = _local_core_instances(node, module_aliases, local_aliases)
            mock_vars = _local_mock_vars(node, module_aliases, local_aliases)
            start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            for ln in range(start, (node.end_lineno or node.lineno) + 1):
                enclosing_aliases.setdefault(ln, local_aliases)
                enclosing_core_vars.setdefault(ln, core_vars)
                enclosing_mock_vars.setdefault(ln, mock_vars)

    findings: list[Violation] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        local_aliases = enclosing_aliases.get(node.lineno, {})
        extracted = _extract_patch_call(node, mp_aliases, module_aliases, local_aliases)
        if extracted is None:
            if is_integration and (factory_target := _mock_factory_core_target(node, module_aliases, local_aliases)):
                findings.append(
                    Violation(
                        "INTEG-CORE-MOCK",
                        rel,
                        node.lineno,
                        f"tests/integration/ 禁止构造核心业务协作者 mock `{factory_target}`；改走真实协作",
                        factory_target,
                    )
                )
            continue
        raw_target, explicit_attr, receiver_expr, is_unittest_patch, is_patch_object = extracted
        resolved = _resolve_target(raw_target, module_aliases, local_aliases)

        is_private = (explicit_attr is not None and _is_private_attr(explicit_attr)) or (
            resolved.startswith(PRODUCTION_PREFIXES) and any(_is_private_attr(seg) for seg in resolved.split(".")[1:])
        )
        if is_private:
            findings.append(
                Violation(
                    "PRIVATE-PATCH",
                    rel,
                    node.lineno,
                    f"patch 私有符号 `{resolved}`；改走显式参数注入或公开 seam",
                    resolved,
                )
            )
            continue

        if not is_integration or _has_valid_io_fault_exemption(
            comment_lines,
            node,
            resolved=resolved,
            explicit_attr=explicit_attr,
            is_unittest_patch=is_unittest_patch,
            is_patch_object=is_patch_object,
            raising_funcs=raising_funcs,
        ):
            continue

        segments = resolved.split(".")
        core_vars = enclosing_core_vars.get(node.lineno, {})
        mock_vars = enclosing_mock_vars.get(node.lineno, frozenset())
        receiver_root = (dotted(receiver_expr) or "").split(".")[0] if receiver_expr is not None else ""
        hits_core_class = any(seg in CORE_BUSINESS_COLLABORATORS for seg in segments)
        hits_core_instance = bool(receiver_root and receiver_root in core_vars)
        hits_core_getter_mock = bool(segments and segments[-1] in CORE_SINGLETON_GETTERS) and (
            _is_mocked_getter_replacement(
                node,
                is_unittest_patch=is_unittest_patch,
                is_patch_object=is_patch_object,
                core_vars=core_vars,
                mock_vars=mock_vars,
                module_aliases=module_aliases,
                local_aliases=local_aliases,
            )
        )
        if hits_core_class or hits_core_instance or hits_core_getter_mock:
            target_label = (
                f"{core_vars[receiver_root]}.{explicit_attr}" if hits_core_instance and explicit_attr else resolved
            )
            findings.append(
                Violation(
                    "INTEG-CORE-MOCK",
                    rel,
                    node.lineno,
                    f"tests/integration/ 禁止 mock 核心业务协作者 `{target_label}`；"
                    "改走真实协作，确属存储/外部 IO 边界故障注入时注明 `# audit-tests: io-fault-injection -- <理由>`",
                    target_label,
                )
            )
    return findings


def _file_stem(path: Path) -> str:
    marker = f".{FRONTEND_TEST_MARKER}."
    return path.name.split(marker, 1)[0] if marker in path.name else path.stem


def _scan_file_shape(root: Path, paths: Sequence[Path]) -> list[Violation]:
    return [
        Violation(
            "NAME-SPLIT", p.relative_to(root).as_posix(), 1, f"文件名带分裂后缀 `_{m.group(1)}`；重命名或并回主文件"
        )
        for p in sorted(paths)
        if (m := SPLIT_SUFFIX_RE.search(_file_stem(p)))
    ]


def _frontend_test_files(frontend_src: Path) -> list[Path]:
    marker = f".{FRONTEND_TEST_MARKER}."
    return sorted(p for p in frontend_src.rglob("*") if p.is_file() and marker in p.name)


def _scan_frontend_layout(root: Path, paths: Sequence[Path]) -> list[Violation]:
    return [
        Violation(
            "FE-TESTS-DIR",
            p.relative_to(root).as_posix(),
            1,
            f"测试文件位于 `{FRONTEND_TESTS_DIR}/` 目录；迁出同级并放",
        )
        for p in sorted(paths)
        if FRONTEND_TESTS_DIR in p.parts
    ]


def baseline_key(v: Violation) -> str:
    return f"{v.rule} {v.path}::{v.target}"


def load_baseline(path: Path | None) -> dict[str, int]:
    if path is None or not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    entries = raw.get("entries", {})
    if not isinstance(entries, dict):
        raise ValueError(f"基线文件 {path} 的 entries 字段必须是对象")
    return {str(k): int(v) for k, v in entries.items()}


def apply_baseline(
    violations: Sequence[Violation],
    baseline: dict[str, int],
    *,
    baseline_label: str = DEFAULT_BASELINE_FILE,
) -> list[Violation]:
    """应用只减不增基线：新违规与计数增长均阻断，已消零或下降的过时条目报 BASELINE-STALE。"""
    if not baseline:
        return sorted(violations, key=lambda v: (v.rule, v.path, v.line))

    active: list[Violation] = []
    eligible_by_key: dict[str, list[Violation]] = defaultdict(list)
    for v in violations:
        if v.rule in BASELINE_ELIGIBLE_RULES and v.target:
            eligible_by_key[baseline_key(v)].append(v)
        else:
            active.append(v)

    for key, items in sorted(eligible_by_key.items()):
        allowed = baseline.get(key, 0)
        if len(items) > allowed:
            active.extend(items[allowed:])

    for key, allowed in sorted(baseline.items()):
        actual = len(eligible_by_key.get(key, ()))
        if actual < allowed:
            msg = f"只减不增基线条目 `{key}` 已从 {allowed} 降至 {actual}，请同步删减基线"
            active.append(Violation("BASELINE-STALE", baseline_label, 1, msg, key))
    return sorted(active, key=lambda v: (v.rule, v.path, v.line))


def _display_baseline_path(root: Path, baseline_path: Path | None) -> str:
    if baseline_path is None:
        return DEFAULT_BASELINE_FILE
    try:
        return baseline_path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return baseline_path.as_posix()


def _is_integration_path(rel_parts: tuple[str, ...]) -> bool:
    for idx, part in enumerate(rel_parts):
        if part == "tests" and idx + 1 < len(rel_parts) and rel_parts[idx + 1] == "integration":
            return True
    return False


def audit(
    root: Path,
    tests_dirs: Sequence[Path],
    frontend_src: Path | None = None,
    baseline_path: Path | None = None,
) -> list[Violation]:
    py_files: list[Path] = []
    seen_files: set[Path] = set()
    for tests_dir in tests_dirs:
        for path in sorted(tests_dir.rglob("*.py")):
            resolved = path.resolve()
            if resolved not in seen_files:
                seen_files.add(resolved)
                py_files.append(path)
    parsed: list[tuple[Path, ast.Module]] = []
    raw_violations: list[Violation] = []

    for path in py_files:
        rel_path = path.relative_to(root)
        rel = rel_path.as_posix()
        text = path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            raw_violations.append(
                Violation("PARSE-FAIL", rel, exc.lineno or 1, f"SyntaxError: {exc.msg}；测试文件无法解析，先修复语法")
            )
            continue
        parsed.append((path, tree))
        raw_violations.extend(_scan_patches(rel, tree, text, is_integration=_is_integration_path(rel_path.parts)))

    raw_violations.extend(_scan_shared_facilities(root, parsed))
    frontend_files = _frontend_test_files(frontend_src) if frontend_src and frontend_src.is_dir() else []
    raw_violations.extend(_scan_file_shape(root, py_files + frontend_files))
    raw_violations.extend(_scan_frontend_layout(root, frontend_files))
    return apply_baseline(
        raw_violations,
        load_baseline(baseline_path),
        baseline_label=_display_baseline_path(root, baseline_path),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ArcReel 测试结构与红线静态护栏")
    parser.add_argument("--root", default=".", help="仓库根目录（默认当前目录）")
    parser.add_argument("--tests", action="append", help="测试目录（相对 root，可重复指定）")
    parser.add_argument("--frontend", default="frontend/src", help="前端源码目录（相对 root）")
    parser.add_argument("--baseline", default=DEFAULT_BASELINE_FILE, help="只减不增基线路径（传空串禁用）")
    parser.add_argument("--check", action="store_true", help="闸门模式：有违规时返回退出码 1")
    parser.add_argument("--json", dest="json_out", help="把违规明细写入 JSON 文件")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    if args.tests:
        tests_dirs = [root / name for name in args.tests]
    else:
        primary, *packages = DEFAULT_TESTS_DIRS
        tests_dirs = [root / primary, *(root / name for name in packages if (root / name).is_dir())]
    for tests_dir in tests_dirs:
        if not tests_dir.is_dir():
            print(f"测试目录不存在：{tests_dir}", file=sys.stderr)
            return 2

    baseline_path = (root / args.baseline) if args.baseline else None
    violations = audit(root, tests_dirs, root / args.frontend, baseline_path=baseline_path)

    if args.json_out:
        payload = {"counts": dict(Counter(v.rule for v in violations)), "violations": [asdict(v) for v in violations]}
        Path(args.json_out).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    for v in violations:
        print(f"{v.rule} {v.path}:{v.line} {v.guidance}")
    if args.check:
        if violations:
            print(f"\n闸门未通过：{len(violations)} 处违规", file=sys.stderr)
            return 1
        print("闸门通过：0 处违规")
        return 0
    if not violations:
        print("0 处违规")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
