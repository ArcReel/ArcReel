#!/usr/bin/env python3
"""静态审计测试目录的确定性结构护栏（stdlib-only，只用 `ast` 与 `tokenize`）。

零基线结构护栏：PARSE-FAIL、CONFTEST-IMPORT、FIXTURE-OVERRIDE、CONFTEST-SHADOW、
NAME-SPLIT、FE-TESTS-DIR、INTEG-PRIVATE-IMPORT。

只减不增红线（Wave 2 #4413 存量登记于 `scripts/audit_tests_baseline.json`）：
- PRIVATE-PATCH：拦截 patch / patch.object / monkeypatch.setattr|delattr 私有符号（含实例级私有属性与别名导入）
- INTEG-CORE-MOCK：`tests/integration/` 禁止 mock 核心业务协作者（含 MagicMock(spec=...)、类型注解 fixture
  实例、向 `use_project_manager`/`use_generation_queue`/`bind_project_manager` 传入假替身，以及非可证真实实例的
  核心单例 getter 打桩）；存储/外部 IO 边界定向故障注入可用真实注释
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
CORE_SINGLETON_GETTER_CLASSES: dict[str, str] = {
    "get_project_manager": "ProjectManager",
    "get_generation_queue": "GenerationQueue",
}
CORE_SINGLETON_GETTERS = frozenset(CORE_SINGLETON_GETTER_CLASSES)
CORE_SCOPE_BINDER_SPECS: dict[str, tuple[int, tuple[str, ...]]] = {
    "bind_project_manager": (0, ("target", "project_manager", "pm", "manager", "instance")),
    "use_project_manager": (1, ("project_manager", "pm", "manager", "target", "instance")),
    "use_generation_queue": (1, ("queue", "target", "instance")),
}
FAKE_CLASS_RE = re.compile(r"^_?(?:Fake|Stub|Dummy|Mock)[A-Z0-9_]\w*$")
IO_ADAPTER_COLLABORATORS = frozenset(
    {"ArtifactManifest", "ProjectArtifactManifestAdapter", "VersionManager", "GridManager"}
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


def _is_mock_factory_expr(expr: ast.expr, module_aliases: dict[str, str], local_aliases: dict[str, str]) -> bool:
    if isinstance(expr, ast.Call):
        callee = dotted(expr.func) or ""
        leaf = _resolve_target(callee, module_aliases, local_aliases).split(".")[-1]
        return leaf in MOCK_FACTORIES or leaf == "SimpleNamespace" or bool(FAKE_CLASS_RE.match(leaf))
    return False


def _walk_current_scope(node: ast.AST) -> list[ast.AST]:
    """仅遍历当前作用域节点，不跨入嵌套函数、类定义或 lambda 体（防子作用域变量污染外层作用域）。"""
    out: list[ast.AST] = []
    stack: list[ast.AST] = list(reversed(list(ast.iter_child_nodes(node))))
    while stack:
        cur = stack.pop()
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        out.append(cur)
        stack.extend(reversed(list(ast.iter_child_nodes(cur))))
    return out


def _target_names(target: ast.expr) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        out: list[str] = []
        for elt in target.elts:
            out.extend(_target_names(elt))
        return out
    if isinstance(target, ast.Starred):
        return _target_names(target.value)
    return []


def _assignment_order_mock_history(
    node: ast.AST,
    module_aliases: dict[str, str],
    local_aliases: dict[str, str],
) -> dict[str, list[tuple[int, bool]]]:
    """按词法行序记录当前作用域局部变量的每次赋值是否为 mock/fake（支持变量转交与重赋真实实例清零）。"""
    history: dict[str, list[tuple[int, bool]]] = defaultdict(list)
    raw_assignments: list[tuple[int, int, str, ast.expr | None]] = []
    for sub in _walk_current_scope(node):
        if isinstance(sub, ast.Assign):
            for target in sub.targets:
                if isinstance(target, ast.Name):
                    raw_assignments.append((sub.lineno, sub.col_offset, target.id, sub.value))
                else:
                    raw_assignments.extend((sub.lineno, sub.col_offset, name, None) for name in _target_names(target))
        elif isinstance(sub, ast.AnnAssign) and isinstance(sub.target, ast.Name) and sub.value is not None:
            raw_assignments.append((sub.lineno, sub.col_offset, sub.target.id, sub.value))
        elif isinstance(sub, (ast.For, ast.AsyncFor)):
            raw_assignments.extend((sub.lineno, sub.col_offset, name, None) for name in _target_names(sub.target))
        elif isinstance(sub, (ast.With, ast.AsyncWith)):
            for item in sub.items:
                if item.optional_vars is not None:
                    raw_assignments.extend(
                        (sub.lineno, sub.col_offset, name, None) for name in _target_names(item.optional_vars)
                    )
        elif isinstance(sub, ast.ExceptHandler) and sub.name:
            raw_assignments.append((sub.lineno, sub.col_offset, sub.name, None))
    current_is_mock: dict[str, bool] = {}
    for lineno, _col, name, value in sorted(raw_assignments, key=lambda item: (item[0], item[1])):
        if value is None:
            is_mock = False
        elif _is_mock_factory_expr(value, module_aliases, local_aliases):
            is_mock = True
        elif isinstance(value, ast.Name):
            is_mock = current_is_mock.get(value.id, False)
        else:
            is_mock = False
        current_is_mock[name] = is_mock
        history[name].append((lineno, is_mock))
    return history


def _var_is_mock_at_line(history: dict[str, list[tuple[int, bool]]], name: str, lineno: int) -> bool:
    entries = history.get(name)
    if not entries:
        return False
    latest: bool | None = None
    for assign_line, is_mock in entries:
        if assign_line < lineno:
            latest = is_mock
        else:
            break
    return bool(latest)


def _extract_binder_target_expr(
    node: ast.Call,
    pos_index: int,
    kw_names: tuple[str, ...],
) -> ast.expr | None:
    for kw_name in kw_names:
        if (kw := _kw_arg(node, kw_name)) is not None:
            return kw
    if pos_index >= 0 and len(node.args) > pos_index:
        return node.args[pos_index]
    return None


def _collect_helper_binder_specs(
    tree: ast.Module,
    module_aliases: dict[str, str],
) -> dict[str, list[tuple[int, tuple[str, ...], str]]]:
    """收集同文件内把参数直接透传给核心范围绑定器的辅助函数（防通过 `_client(monkeypatch, fake_pm)` 绕过）。"""
    funcs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs[stmt.name] = stmt

    specs: dict[str, list[tuple[int, tuple[str, ...], str]]] = {
        name: [(pos, kws, name)] for name, (pos, kws) in CORE_SCOPE_BINDER_SPECS.items()
    }
    for _ in range(3):
        changed = False
        for fn_name, fn in funcs.items():
            local_aliases = alias_map_from(fn)
            pos_params = [a.arg for a in (*fn.args.posonlyargs, *fn.args.args)]
            kwonly_params = {a.arg for a in fn.args.kwonlyargs}
            scope_nodes = _walk_current_scope(fn)
            reassigned_lines: dict[str, list[int]] = defaultdict(list)
            for sub in scope_nodes:
                if isinstance(sub, ast.Assign):
                    for target in sub.targets:
                        if isinstance(target, ast.Name) and not (
                            isinstance(sub.value, ast.Name) and sub.value.id == target.id
                        ):
                            reassigned_lines[target.id].append(sub.lineno)
                elif (
                    isinstance(sub, ast.AnnAssign)
                    and isinstance(sub.target, ast.Name)
                    and sub.value is not None
                    and not (isinstance(sub.value, ast.Name) and sub.value.id == sub.target.id)
                ):
                    reassigned_lines[sub.target.id].append(sub.lineno)
            for sub in scope_nodes:
                if not isinstance(sub, ast.Call):
                    continue
                callee = call_name(sub)
                if callee is None:
                    continue
                leaf = _resolve_target(callee, module_aliases, local_aliases).split(".")[-1]
                for pos_index, kw_names, binder_leaf in specs.get(leaf, ()):
                    expr = _extract_binder_target_expr(sub, pos_index, kw_names)
                    if not isinstance(expr, ast.Name):
                        continue
                    param_name = expr.id
                    if any(assign_line < sub.lineno for assign_line in reassigned_lines.get(param_name, ())):
                        continue
                    if param_name in pos_params:
                        entry = (pos_params.index(param_name), (param_name,), binder_leaf)
                    elif param_name in kwonly_params:
                        entry = (-1, (param_name,), binder_leaf)
                    else:
                        continue
                    bucket = specs.setdefault(fn_name, [])
                    if entry not in bucket:
                        bucket.append(entry)
                        changed = True
        if not changed:
            break
    return specs


def _mock_scope_binder_target(
    node: ast.Call,
    mock_var_history: dict[str, list[tuple[int, bool]]],
    module_aliases: dict[str, str],
    local_aliases: dict[str, str],
    binder_specs: dict[str, list[tuple[int, tuple[str, ...], str]]] | None = None,
) -> list[str]:
    """拦截向 `use_project_manager` / `use_generation_queue` / `bind_project_manager`（含同文件透传 helper）传入 mock 或自定义 Fake 替身。"""
    raw_name = call_name(node)
    if raw_name is None:
        return []
    resolved = _resolve_target(raw_name, module_aliases, local_aliases)
    leaf = resolved.split(".")[-1]
    effective_specs = (
        binder_specs
        if binder_specs is not None
        else {name: [(pos, kws, name)] for name, (pos, kws) in CORE_SCOPE_BINDER_SPECS.items()}
    )
    entries = effective_specs.get(leaf)
    if not entries:
        return []
    hits: list[str] = []
    for pos_index, kw_names, binder_leaf in entries:
        target_expr = _extract_binder_target_expr(node, pos_index, kw_names)
        if target_expr is None:
            continue
        if _is_mock_factory_expr(target_expr, module_aliases, local_aliases):
            callee = dotted(target_expr.func) if isinstance(target_expr, ast.Call) else ""
            mock_leaf = _resolve_target(callee or "", module_aliases, local_aliases).split(".")[-1]
            hits.append(f"{binder_leaf}({mock_leaf})")
        elif isinstance(target_expr, ast.Name) and _var_is_mock_at_line(mock_var_history, target_expr.id, node.lineno):
            hits.append(f"{binder_leaf}({target_expr.id})")
    return hits


def _module_top_level_aliases(
    root: Path | None,
    module_name: str,
    cache: dict[str, dict[str, str]],
) -> dict[str, str]:
    if root is None or not module_name:
        return {}
    if module_name in cache:
        return cache[module_name]
    rel_parts = module_name.split(".")
    candidates = [
        root.joinpath(*rel_parts).with_suffix(".py"),
        root.joinpath(*rel_parts, "__init__.py"),
    ]
    aliases: dict[str, str] = {}
    for candidate in candidates:
        if candidate.is_file():
            try:
                parsed = ast.parse(candidate.read_text(encoding="utf-8"))
            except OSError, SyntaxError:
                break
            aliases = _top_level_aliases(parsed)
            break
    cache[module_name] = aliases
    return aliases


def _resolve_consumer_imported_attr(
    root: Path | None,
    resolved: str,
    cache: dict[str, dict[str, str]],
) -> str:
    """将 `consumer_mod.aliased_getter` 顺着目标模块的顶层 import 还原为真实符号（防别名绕过）。"""
    if root is None or "." not in resolved:
        return resolved
    current = resolved
    for _ in range(4):
        mod_name, _, attr = current.rpartition(".")
        if not mod_name or not attr:
            break
        aliases = _module_top_level_aliases(root, mod_name, cache)
        mapped = aliases.get(attr)
        if not mapped or mapped == current:
            break
        current = mapped
    return current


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


def _is_io_boundary_target(resolved: str, receiver_core_cls: str | None) -> bool:
    """仅持久化/存储适配器协作者允许标注 IO 故障注入豁免；纯业务协作者（如 ProjectManager）应直接注入底层 OS/存储 IO 边界。"""
    if receiver_core_cls is not None:
        return receiver_core_cls in IO_ADAPTER_COLLABORATORS
    return any(seg in IO_ADAPTER_COLLABORATORS for seg in resolved.split("."))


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
    receiver_core_cls: str | None,
    is_unittest_patch: bool,
    is_patch_object: bool,
    raising_funcs: frozenset[str],
) -> bool:
    end = node.end_lineno or node.lineno
    if not any(ln in comment_lines for ln in range(node.lineno, end + 1)):
        return False
    if not _is_io_boundary_target(resolved, receiver_core_cls):
        return False
    return _is_fault_injecting_patch(
        node,
        is_unittest_patch=is_unittest_patch,
        is_patch_object=is_patch_object,
        raising_funcs=raising_funcs,
    )


def _direct_core_class_call(
    expr: ast.expr | None, module_aliases: dict[str, str], local_aliases: dict[str, str]
) -> str | None:
    """仅当 expr 是直接调用核心业务协作者构造器（如 `ProjectManager(...)`）时返回类名，忽略关键字参数中的 `spec=...`。"""
    if not isinstance(expr, ast.Call):
        return None
    raw = dotted(expr.func)
    if not raw:
        return None
    leaf = _resolve_target(raw, module_aliases, local_aliases).split(".")[-1]
    return leaf if leaf in CORE_BUSINESS_COLLABORATORS else None


def _annotation_core_class(
    annotation: ast.expr | None, module_aliases: dict[str, str], local_aliases: dict[str, str]
) -> str | None:
    """提取参数/变量类型注解对应的核心协作者类名（支持 Optional / Union-None / Annotated，不匹配 Callable 等容器）。"""
    if annotation is None:
        return None
    if isinstance(annotation, (ast.Name, ast.Attribute)):
        raw = dotted(annotation)
        if not raw:
            return None
        leaf = _resolve_target(raw, module_aliases, local_aliases).split(".")[-1]
        return leaf if leaf in CORE_BUSINESS_COLLABORATORS else None
    if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
        left = _annotation_core_class(annotation.left, module_aliases, local_aliases)
        right = _annotation_core_class(annotation.right, module_aliases, local_aliases)
        if left and right is None and isinstance(annotation.right, ast.Constant) and annotation.right.value is None:
            return left
        if right and left is None and isinstance(annotation.left, ast.Constant) and annotation.left.value is None:
            return right
        return None
    if isinstance(annotation, ast.Subscript):
        base = (dotted(annotation.value) or "").split(".")[-1]
        if base == "Optional":
            return _annotation_core_class(annotation.slice, module_aliases, local_aliases)
        if base == "Annotated" and isinstance(annotation.slice, ast.Tuple) and annotation.slice.elts:
            return _annotation_core_class(annotation.slice.elts[0], module_aliases, local_aliases)
        if base == "Union" and isinstance(annotation.slice, ast.Tuple):
            non_none = [
                elt for elt in annotation.slice.elts if not (isinstance(elt, ast.Constant) and elt.value is None)
            ]
            if len(non_none) == 1:
                return _annotation_core_class(non_none[0], module_aliases, local_aliases)
    return None


def _assignment_order_core_history(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    module_aliases: dict[str, str],
    local_aliases: dict[str, str],
) -> dict[str, list[tuple[int, str | None, bool]]]:
    """按词法行序记录当前作用域局部变量的核心协作者类型及是否可静态证明为真实实例。

    每条记录为 `(lineno, cls_name, provably_real)`：
    - 带类型注解的参数或直接构造器赋值（`pm = ProjectManager(...)`）记为 `provably_real=True`；
    - 带类型注解但由未知调用赋值的局部变量（`pm: ProjectManager = helper()`）保留 `cls_name` 以继续拦住
      `monkeypatch.setattr(pm, ...)`，但 `provably_real=False`，不可用于 getter 白名单放行；
    - 拆包、循环、with-as、except-as 或 mock 重赋均清零，且不跨入嵌套函数/类/lambda 作用域。
    """
    history: dict[str, list[tuple[int, str | None, bool]]] = defaultdict(list)
    current_state: dict[str, tuple[str | None, bool]] = {}
    for arg in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs):
        cls_name = _annotation_core_class(arg.annotation, module_aliases, local_aliases)
        if cls_name is not None:
            current_state[arg.arg] = (cls_name, True)
            history[arg.arg].append((0, cls_name, True))

    raw_assignments: list[tuple[int, int, str, ast.expr | None, ast.expr | None, bool]] = []
    for sub in _walk_current_scope(fn):
        if isinstance(sub, ast.Assign):
            for target in sub.targets:
                if isinstance(target, ast.Name):
                    raw_assignments.append((sub.lineno, sub.col_offset, target.id, None, sub.value, False))
                else:
                    raw_assignments.extend(
                        (sub.lineno, sub.col_offset, name, None, None, True) for name in _target_names(target)
                    )
        elif isinstance(sub, ast.AnnAssign) and isinstance(sub.target, ast.Name):
            raw_assignments.append((sub.lineno, sub.col_offset, sub.target.id, sub.annotation, sub.value, False))
        elif isinstance(sub, (ast.For, ast.AsyncFor)):
            raw_assignments.extend(
                (sub.lineno, sub.col_offset, name, None, None, True) for name in _target_names(sub.target)
            )
        elif isinstance(sub, (ast.With, ast.AsyncWith)):
            for item in sub.items:
                if item.optional_vars is not None:
                    raw_assignments.extend(
                        (sub.lineno, sub.col_offset, name, None, None, True)
                        for name in _target_names(item.optional_vars)
                    )
        elif isinstance(sub, ast.ExceptHandler) and sub.name:
            raw_assignments.append((sub.lineno, sub.col_offset, sub.name, None, None, True))

    for lineno, _col, name, annotation, value, is_opaque_binding in sorted(
        raw_assignments, key=lambda item: (item[0], item[1])
    ):
        cls_name: str | None = None
        provably_real = False
        if is_opaque_binding:
            cls_name, provably_real = None, False
        elif value is None:
            cls_name = _annotation_core_class(annotation, module_aliases, local_aliases)
            provably_real = False
        elif _is_mock_factory_expr(value, module_aliases, local_aliases):
            cls_name, provably_real = None, False
        elif (direct := _direct_core_class_call(value, module_aliases, local_aliases)) is not None:
            cls_name, provably_real = direct, True
        elif isinstance(value, ast.Name):
            cls_name, provably_real = current_state.get(value.id, (None, False))
            if cls_name is None:
                cls_name = _annotation_core_class(annotation, module_aliases, local_aliases)
        else:
            cls_name = _annotation_core_class(annotation, module_aliases, local_aliases)
            provably_real = False
        current_state[name] = (cls_name, provably_real)
        history[name].append((lineno, cls_name, provably_real))
    return history


def _var_core_state_at_line(
    history: dict[str, list[tuple[int, str | None, bool]]], name: str, lineno: int
) -> tuple[str | None, bool]:
    entries = history.get(name)
    if not entries:
        return None, False
    latest: tuple[str | None, bool] = (None, False)
    for assign_line, cls_name, provably_real in entries:
        if assign_line < lineno:
            latest = (cls_name, provably_real)
        else:
            break
    return latest


def _is_zero_arg_lambda(node: ast.expr) -> bool:
    if not isinstance(node, ast.Lambda):
        return False
    args = node.args
    positional_required = len(args.posonlyargs) + len(args.args) - len(args.defaults)
    kwonly_required = sum(1 for default in args.kw_defaults if default is None)
    return positional_required == 0 and kwonly_required == 0


def _is_provably_real_core_getter_replacement(
    node: ast.Call,
    *,
    expected_cls: str,
    is_unittest_patch: bool,
    is_patch_object: bool,
    core_history: dict[str, list[tuple[int, str | None, bool]]],
    mock_history: dict[str, list[tuple[int, bool]]],
    module_aliases: dict[str, str],
    local_aliases: dict[str, str],
) -> bool:
    """严格白名单：仅当核心单例 getter 替换可静态证明返回目标真实核心实例（`ProjectManager` / `GenerationQueue`）时放行。"""
    if is_unittest_patch:
        if _kw_arg(node, "side_effect") is not None:
            return False
        rv = _kw_arg(node, "return_value")
        new_arg = _kw_arg(node, "new")
        if rv is not None and new_arg is None:
            target_expr: ast.expr | None = rv
        else:
            repl = _patch_replacement_expr(node, is_unittest_patch=True, is_patch_object=is_patch_object)
            if repl is None or not _is_zero_arg_lambda(repl):
                return False
            assert isinstance(repl, ast.Lambda)
            target_expr = repl.body
    else:
        repl = _patch_replacement_expr(node, is_unittest_patch=False, is_patch_object=False)
        if repl is None or not _is_zero_arg_lambda(repl):
            return False
        assert isinstance(repl, ast.Lambda)
        target_expr = repl.body

    if _direct_core_class_call(target_expr, module_aliases, local_aliases) == expected_cls:
        return True
    if isinstance(target_expr, ast.Name):
        cls_name, provably_real = _var_core_state_at_line(core_history, target_expr.id, node.lineno)
        return (
            provably_real
            and cls_name == expected_cls
            and not _var_is_mock_at_line(mock_history, target_expr.id, node.lineno)
        )
    return False


def _scan_integration_private_imports(rel: str, tree: ast.Module) -> list[Violation]:
    """零基线红线：tests/integration/ 禁止从生产模块导入私有符号（`from lib.i18n import _` 单字符翻译函数除外）。"""
    findings: list[Violation] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith(PRODUCTION_PREFIXES):
            for alias in node.names:
                if _is_private_attr(alias.name) and not (node.module == "lib.i18n" and alias.name == "_"):
                    target = f"{node.module}.{alias.name}"
                    findings.append(
                        Violation(
                            "INTEG-PRIVATE-IMPORT",
                            rel,
                            node.lineno,
                            f"tests/integration/ 禁止导入生产模块私有符号 `{target}`；改经公开入口或领域契约验证",
                            target,
                        )
                    )
    return findings


def _scan_patches(
    rel: str,
    tree: ast.Module,
    text: str,
    *,
    is_integration: bool,
    root: Path | None = None,
    module_alias_cache: dict[str, dict[str, str]] | None = None,
) -> list[Violation]:
    module_aliases = _top_level_aliases(tree)
    mp_aliases = _monkeypatch_context_aliases(tree)
    comment_lines = _io_fault_comment_lines(text) if is_integration else frozenset()
    raising_funcs = _raising_func_names(tree) if is_integration else frozenset()
    alias_cache = module_alias_cache if module_alias_cache is not None else {}
    binder_specs = _collect_helper_binder_specs(tree, module_aliases) if is_integration else {}
    enclosing_aliases: dict[int, dict[str, str]] = {}
    enclosing_core_history: dict[int, dict[str, list[tuple[int, str | None, bool]]]] = {}
    enclosing_mock_history: dict[int, dict[str, list[tuple[int, bool]]]] = {}

    func_nodes = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    # 按作用域行跨度从大到小覆写，确保嵌套内层函数在自身行段覆盖外层函数映射
    func_nodes.sort(
        key=lambda fn: (
            (fn.end_lineno or fn.lineno) - min([fn.lineno, *(d.lineno for d in fn.decorator_list)]),
            -fn.lineno,
        ),
        reverse=True,
    )
    for node in func_nodes:
        local_aliases = alias_map_from(node)
        core_history = _assignment_order_core_history(node, module_aliases, local_aliases)
        mock_history = _assignment_order_mock_history(node, module_aliases, local_aliases)
        start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
        for ln in range(start, (node.end_lineno or node.lineno) + 1):
            enclosing_aliases[ln] = local_aliases
            enclosing_core_history[ln] = core_history
            enclosing_mock_history[ln] = mock_history

    findings: list[Violation] = []
    if is_integration:
        findings.extend(_scan_integration_private_imports(rel, tree))

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        local_aliases = enclosing_aliases.get(node.lineno, {})
        mock_history = enclosing_mock_history.get(node.lineno, {})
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
            elif is_integration and (
                binder_targets := _mock_scope_binder_target(
                    node, mock_history, module_aliases, local_aliases, binder_specs=binder_specs
                )
            ):
                findings.extend(
                    Violation(
                        "INTEG-CORE-MOCK",
                        rel,
                        node.lineno,
                        f"tests/integration/ 禁止向范围绑定器传入 mock/fake 替身 `{binder_target}`；改传真实 ProjectManager / GenerationQueue 实例",
                        binder_target,
                    )
                    for binder_target in binder_targets
                )
            continue
        raw_target, explicit_attr, receiver_expr, is_unittest_patch, is_patch_object = extracted
        resolved = _resolve_target(raw_target, module_aliases, local_aliases)
        canonical_resolved = _resolve_consumer_imported_attr(root, resolved, alias_cache)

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

        if not is_integration:
            continue

        segments = resolved.split(".")
        canonical_segments = canonical_resolved.split(".")
        core_history = enclosing_core_history.get(node.lineno, {})
        receiver_root = (dotted(receiver_expr) or "").split(".")[0] if receiver_expr is not None else ""
        receiver_core_cls = (
            _var_core_state_at_line(core_history, receiver_root, node.lineno)[0] if receiver_root else None
        )
        if _has_valid_io_fault_exemption(
            comment_lines,
            node,
            resolved=resolved,
            receiver_core_cls=receiver_core_cls,
            is_unittest_patch=is_unittest_patch,
            is_patch_object=is_patch_object,
            raising_funcs=raising_funcs,
        ):
            continue
        hits_core_class = any(seg in CORE_BUSINESS_COLLABORATORS for seg in segments) or any(
            seg in CORE_BUSINESS_COLLABORATORS for seg in canonical_segments
        )
        hits_core_instance = receiver_core_cls is not None
        getter_name = (
            segments[-1]
            if segments and segments[-1] in CORE_SINGLETON_GETTER_CLASSES
            else canonical_segments[-1]
            if canonical_segments and canonical_segments[-1] in CORE_SINGLETON_GETTER_CLASSES
            else None
        )
        hits_core_getter_mock = getter_name is not None and not _is_provably_real_core_getter_replacement(
            node,
            expected_cls=CORE_SINGLETON_GETTER_CLASSES[getter_name],
            is_unittest_patch=is_unittest_patch,
            is_patch_object=is_patch_object,
            core_history=core_history,
            mock_history=mock_history,
            module_aliases=module_aliases,
            local_aliases=local_aliases,
        )
        if hits_core_class or hits_core_instance or hits_core_getter_mock:
            target_label = f"{receiver_core_cls}.{explicit_attr}" if hits_core_instance and explicit_attr else resolved
            guidance = (
                f"tests/integration/ 禁止用非可证真实实例打桩核心单例入口 `{target_label}`；"
                "改用 `use_project_manager` / `use_generation_queue` 注入真实实例"
                if hits_core_getter_mock and not hits_core_class and not hits_core_instance
                else f"tests/integration/ 禁止 mock 核心业务协作者 `{target_label}`；"
                "改走真实协作，确属存储/外部 IO 边界故障注入时注明 `# audit-tests: io-fault-injection -- <理由>`"
            )
            findings.append(Violation("INTEG-CORE-MOCK", rel, node.lineno, guidance, target_label))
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
    module_alias_cache: dict[str, dict[str, str]] = {}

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
        raw_violations.extend(
            _scan_patches(
                rel,
                tree,
                text,
                is_integration=_is_integration_path(rel_path.parts),
                root=root,
                module_alias_cache=module_alias_cache,
            )
        )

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
