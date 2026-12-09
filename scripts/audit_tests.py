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
    """仅按当前词法作用域收集 import 别名映射，不跨入嵌套函数/类/lambda 体（防无关子作用域 import 污染）。"""
    aliases: dict[str, str] = {}
    for sub in _walk_current_scope(node):
        if isinstance(sub, ast.Import):
            for alias in sub.names:
                aliases[alias.asname or alias.name] = alias.name
        elif isinstance(sub, ast.ImportFrom) and sub.module:
            for alias in sub.names:
                if alias.name != "*":
                    aliases[alias.asname or alias.name] = f"{sub.module}.{alias.name}"
    return aliases


def _top_level_aliases(tree: ast.Module) -> dict[str, str]:
    """仅按模块词法作用域收集导入别名，不跨入函数或类体。"""
    return alias_map_from(tree)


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


def _unwrap_named_expr(expr: ast.expr) -> ast.expr:
    while isinstance(expr, ast.NamedExpr):
        expr = expr.value
    return expr


def _is_mock_factory_expr(expr: ast.expr, module_aliases: dict[str, str], local_aliases: dict[str, str]) -> bool:
    expr = _unwrap_named_expr(expr)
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


def _pattern_names(pattern: ast.pattern) -> list[str]:
    names: list[str] = []
    for sub in ast.walk(pattern):
        if isinstance(sub, (ast.MatchAs, ast.MatchStar)) and sub.name:
            names.append(sub.name)
        elif isinstance(sub, ast.MatchMapping) and sub.rest:
            names.append(sub.rest)
    return names


@dataclass(frozen=True, slots=True)
class _VarState:
    may_be_mock: bool = False
    core_classes: frozenset[str] = frozenset()
    provably_real_cls: str | None = None


def _join_var(a: _VarState, b: _VarState) -> _VarState:
    return _VarState(
        may_be_mock=a.may_be_mock or b.may_be_mock,
        core_classes=a.core_classes | b.core_classes,
        provably_real_cls=a.provably_real_cls if a.provably_real_cls == b.provably_real_cls else None,
    )


def _join_env(env1: dict[str, _VarState], env2: dict[str, _VarState]) -> dict[str, _VarState]:
    keys = set(env1) | set(env2)
    return {k: _join_var(env1.get(k, _VarState()), env2.get(k, _VarState())) for k in keys}


def _join_arg_states(
    s1: dict[int, _VarState],
    s2: dict[int, _VarState],
) -> dict[int, _VarState]:
    keys = set(s1) | set(s2)
    return {k: _join_var(s1.get(k, _VarState()), s2.get(k, _VarState())) for k in keys}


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


def _method_kind(owner_cls: str | None, fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    if owner_cls is None:
        return "function"
    decs = {(dotted(dec) or "").split(".")[-1] for dec in fn.decorator_list}
    if "staticmethod" in decs:
        return "staticmethod"
    if "classmethod" in decs:
        return "classmethod"
    return "instance"


def _effective_pos_index(raw_pos: int, method_kind: str, *, bound_receiver: bool) -> int | None:
    if raw_pos < 0:
        return -1
    if method_kind == "classmethod" or (method_kind == "instance" and bound_receiver):
        return None if raw_pos == 0 else raw_pos - 1
    return raw_pos


def _lookup_binder_entries(
    call: ast.Call,
    enclosing_cls: str | None,
    module_aliases: dict[str, str],
    local_aliases: dict[str, str],
    specs: dict[tuple[str | None, str], tuple[str, list[tuple[int, tuple[str, ...], str]]]],
) -> list[tuple[int, tuple[str, ...], str]]:
    callee = call_name(call)
    if callee is None:
        return []
    found: tuple[str, list[tuple[int, tuple[str, ...], str]]] | None = None
    bound_receiver = False
    if "." in callee:
        recv, _, method = callee.rpartition(".")
        if (
            enclosing_cls is not None
            and recv in ("self", "cls")
            and (found := specs.get((enclosing_cls, method))) is not None
        ):
            bound_receiver = recv == "self" or found[0] == "classmethod"
        else:
            recv_leaf = _resolve_target(recv, module_aliases, local_aliases).split(".")[-1]
            if (found := specs.get((recv_leaf, method))) is not None:
                bound_receiver = found[0] == "classmethod"
    if found is None:
        leaf = _resolve_target(callee, module_aliases, local_aliases).split(".")[-1]
        found = specs.get((None, leaf))
    if found is None:
        return []
    method_kind, raw_entries = found
    resolved_entries: list[tuple[int, tuple[str, ...], str]] = []
    for raw_pos, kw_names, binder_leaf in raw_entries:
        eff_pos = _effective_pos_index(raw_pos, method_kind, bound_receiver=bound_receiver)
        if eff_pos is not None:
            resolved_entries.append((eff_pos, kw_names, binder_leaf))
    return resolved_entries


def _collect_helper_binder_specs(
    tree: ast.Module,
    module_aliases: dict[str, str],
) -> dict[tuple[str | None, str], tuple[str, list[tuple[int, tuple[str, ...], str]]]]:
    """收集同文件内（含模块函数与类方法/@classmethod/@staticmethod）把参数直接透传给核心范围绑定器的辅助函数。"""
    helpers: list[tuple[str | None, str, ast.FunctionDef | ast.AsyncFunctionDef, str]] = []
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            helpers.append((None, stmt.name, stmt, "function"))
        elif isinstance(stmt, ast.ClassDef):
            helpers.extend(
                (stmt.name, member.name, member, _method_kind(stmt.name, member))
                for member in stmt.body
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
            )

    specs: dict[tuple[str | None, str], tuple[str, list[tuple[int, tuple[str, ...], str]]]] = {
        (None, name): ("function", [(pos, kws, name)]) for name, (pos, kws) in CORE_SCOPE_BINDER_SPECS.items()
    }
    while True:
        changed = False
        for owner_cls, fn_name, fn, method_kind in helpers:
            local_aliases = alias_map_from(fn)
            all_pos = [a.arg for a in (*fn.args.posonlyargs, *fn.args.args)]
            implicit_receiver = all_pos[0] if method_kind in ("instance", "classmethod") and all_pos else None
            kwonly_params = {a.arg for a in fn.args.kwonlyargs}
            scope_nodes = _walk_current_scope(fn)
            reassigned_positions: dict[str, list[tuple[int, int]]] = defaultdict(list)
            for sub in scope_nodes:
                if isinstance(sub, ast.Assign):
                    for target in sub.targets:
                        if isinstance(target, ast.Name):
                            if not (isinstance(sub.value, ast.Name) and sub.value.id == target.id):
                                reassigned_positions[target.id].append((sub.lineno, sub.col_offset))
                        else:
                            for name in _target_names(target):
                                reassigned_positions[name].append((sub.lineno, sub.col_offset))
                elif isinstance(sub, (ast.AnnAssign, ast.NamedExpr)) and isinstance(sub.target, ast.Name):
                    if isinstance(sub, ast.NamedExpr) or (
                        sub.value is not None
                        and not (isinstance(sub.value, ast.Name) and sub.value.id == sub.target.id)
                    ):
                        reassigned_positions[sub.target.id].append((sub.lineno, sub.col_offset))
                elif isinstance(sub, (ast.For, ast.AsyncFor)):
                    for name in _target_names(sub.target):
                        reassigned_positions[name].append((sub.lineno, sub.col_offset))
                elif isinstance(sub, (ast.With, ast.AsyncWith)):
                    for item in sub.items:
                        if item.optional_vars is not None:
                            for name in _target_names(item.optional_vars):
                                reassigned_positions[name].append((sub.lineno, sub.col_offset))
                elif isinstance(sub, ast.ExceptHandler) and sub.name:
                    reassigned_positions[sub.name].append((sub.lineno, sub.col_offset))
            for sub in scope_nodes:
                if not isinstance(sub, ast.Call):
                    continue
                call_pos = (sub.lineno, sub.col_offset)
                for pos_index, kw_names, binder_leaf in _lookup_binder_entries(
                    sub, owner_cls, module_aliases, local_aliases, specs
                ):
                    expr = _extract_binder_target_expr(sub, pos_index, kw_names)
                    if not isinstance(expr, ast.Name):
                        continue
                    param_name = expr.id
                    if param_name == implicit_receiver:
                        continue
                    if any(pos < call_pos for pos in reassigned_positions.get(param_name, ())):
                        continue
                    if param_name in all_pos:
                        entry = (all_pos.index(param_name), (param_name,), binder_leaf)
                    elif param_name in kwonly_params:
                        entry = (-1, (param_name,), binder_leaf)
                    else:
                        continue
                    _, bucket = specs.setdefault((owner_cls, fn_name), (method_kind, []))
                    if entry not in bucket:
                        bucket.append(entry)
                        changed = True
        if not changed:
            break
    return specs


def _mock_scope_binder_target(
    node: ast.Call,
    env: dict[str, _VarState],
    call_arg_states: dict[int, _VarState],
    enclosing_cls: str | None,
    module_aliases: dict[str, str],
    local_aliases: dict[str, str],
    binder_specs: dict[tuple[str | None, str], tuple[str, list[tuple[int, tuple[str, ...], str]]]] | None = None,
) -> list[str]:
    """拦截向 `use_project_manager` / `use_generation_queue` / `bind_project_manager`（含函数/类方法 helper）传入 mock 或自定义 Fake 替身。"""
    effective_specs: dict[tuple[str | None, str], tuple[str, list[tuple[int, tuple[str, ...], str]]]] = (
        binder_specs
        if binder_specs is not None
        else {(None, name): ("function", [(pos, kws, name)]) for name, (pos, kws) in CORE_SCOPE_BINDER_SPECS.items()}
    )
    entries = _lookup_binder_entries(node, enclosing_cls, module_aliases, local_aliases, effective_specs)
    if not entries:
        return []
    hits: list[str] = []
    for pos_index, kw_names, binder_leaf in entries:
        raw_expr = _extract_binder_target_expr(node, pos_index, kw_names)
        if raw_expr is None:
            continue
        target_expr = _unwrap_named_expr(raw_expr)
        state = call_arg_states.get(id(raw_expr))
        if state is None:
            if _is_mock_factory_expr(target_expr, module_aliases, local_aliases):
                state = _VarState(may_be_mock=True)
            elif isinstance(target_expr, ast.Name):
                state = env.get(target_expr.id, _VarState())
            else:
                state = _VarState()
        if not state.may_be_mock:
            continue
        if _is_mock_factory_expr(target_expr, module_aliases, local_aliases):
            callee = dotted(target_expr.func) if isinstance(target_expr, ast.Call) else ""
            label = _resolve_target(callee or "", module_aliases, local_aliases).split(".")[-1]
        elif isinstance(target_expr, ast.Name):
            label = target_expr.id
        else:
            label = "expr"
        hits.append(f"{binder_leaf}({label})")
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


def _is_io_boundary_target(resolved: str, receiver_core_classes: frozenset[str]) -> bool:
    """仅持久化/存储适配器协作者允许标注 IO 故障注入豁免；纯业务协作者（如 ProjectManager）应直接注入底层 OS/存储 IO 边界。"""
    if receiver_core_classes:
        return receiver_core_classes.issubset(IO_ADAPTER_COLLABORATORS)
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
    receiver_core_classes: frozenset[str],
    is_unittest_patch: bool,
    is_patch_object: bool,
    raising_funcs: frozenset[str],
) -> bool:
    end = node.end_lineno or node.lineno
    if not any(ln in comment_lines for ln in range(node.lineno, end + 1)):
        return False
    if not _is_io_boundary_target(resolved, receiver_core_classes):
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
    annotation: ast.expr | None,
    module_aliases: dict[str, str],
    local_aliases: dict[str, str],
    *,
    allow_nullable: bool = True,
) -> str | None:
    """提取参数/变量类型注解对应的核心协作者类名（`allow_nullable=False` 时拒绝 `Optional` / `T | None`）。"""
    if annotation is None:
        return None
    if isinstance(annotation, (ast.Name, ast.Attribute)):
        raw = dotted(annotation)
        if not raw:
            return None
        leaf = _resolve_target(raw, module_aliases, local_aliases).split(".")[-1]
        return leaf if leaf in CORE_BUSINESS_COLLABORATORS else None
    if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
        if not allow_nullable:
            return None
        left = _annotation_core_class(annotation.left, module_aliases, local_aliases, allow_nullable=True)
        right = _annotation_core_class(annotation.right, module_aliases, local_aliases, allow_nullable=True)
        if left and right is None and isinstance(annotation.right, ast.Constant) and annotation.right.value is None:
            return left
        if right and left is None and isinstance(annotation.left, ast.Constant) and annotation.left.value is None:
            return right
        return None
    if isinstance(annotation, ast.Subscript):
        base = (dotted(annotation.value) or "").split(".")[-1]
        if base == "Optional":
            if not allow_nullable:
                return None
            return _annotation_core_class(annotation.slice, module_aliases, local_aliases, allow_nullable=True)
        if base == "Annotated" and isinstance(annotation.slice, ast.Tuple) and annotation.slice.elts:
            return _annotation_core_class(
                annotation.slice.elts[0], module_aliases, local_aliases, allow_nullable=allow_nullable
            )
        if base == "Union" and isinstance(annotation.slice, ast.Tuple):
            if not allow_nullable:
                return None
            non_none = [
                elt for elt in annotation.slice.elts if not (isinstance(elt, ast.Constant) and elt.value is None)
            ]
            if len(non_none) == 1:
                return _annotation_core_class(non_none[0], module_aliases, local_aliases, allow_nullable=True)
    return None


def _args_param_defaults(args: ast.arguments) -> tuple[set[str], dict[str, ast.expr]]:
    pos = [*args.posonlyargs, *args.args]
    param_names = {a.arg for a in (*pos, *args.kwonlyargs)}
    if args.vararg:
        param_names.add(args.vararg.arg)
    if args.kwarg:
        param_names.add(args.kwarg.arg)
    defaults: dict[str, ast.expr] = {}
    if args.defaults:
        for param, default in zip(pos[-len(args.defaults) :], args.defaults, strict=True):
            defaults[param.arg] = default
    for param, default in zip(args.kwonlyargs, args.kw_defaults, strict=True):
        if default is not None:
            defaults[param.arg] = default
    return param_names, defaults


def _scope_bound_names(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[set[str], set[str], set[str], set[str]]:
    """返回函数直接作用域内的 (assigned, local_bound, nonlocals, globals)。"""
    assigned: set[str] = set()
    local_bound, _ = _args_param_defaults(fn.args)
    nonlocals: set[str] = set()
    globals_: set[str] = set()
    stack: list[ast.AST] = list(reversed(list(ast.iter_child_nodes(fn))))
    while stack:
        sub = stack.pop()
        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            assigned.add(sub.name)
            continue
        if isinstance(sub, ast.Lambda):
            continue
        if isinstance(sub, ast.Nonlocal):
            nonlocals.update(sub.names)
        elif isinstance(sub, ast.Global):
            globals_.update(sub.names)
        elif isinstance(sub, ast.Assign):
            for target in sub.targets:
                assigned.update(_target_names(target))
        elif isinstance(sub, ast.AnnAssign):
            if sub.value is not None:
                assigned.update(_target_names(sub.target))
            elif isinstance(sub.target, ast.Name):
                local_bound.add(sub.target.id)
        elif isinstance(sub, (ast.AugAssign, ast.NamedExpr)):
            assigned.update(_target_names(sub.target))
        elif isinstance(sub, ast.Delete):
            for target in sub.targets:
                assigned.update(_target_names(target))
        elif isinstance(sub, (ast.For, ast.AsyncFor)):
            assigned.update(_target_names(sub.target))
        elif isinstance(sub, (ast.With, ast.AsyncWith)):
            for item in sub.items:
                if item.optional_vars is not None:
                    assigned.update(_target_names(item.optional_vars))
        elif isinstance(sub, ast.ExceptHandler) and sub.name:
            assigned.add(sub.name)
        elif isinstance(sub, ast.Match):
            for case in sub.cases:
                assigned.update(_pattern_names(case.pattern))
        elif isinstance(sub, (ast.Import, ast.ImportFrom)):
            for alias in sub.names:
                if alias.name != "*":
                    assigned.add(alias.asname or alias.name.split(".")[0])
        stack.extend(reversed(list(ast.iter_child_nodes(sub))))
    local_bound |= assigned
    local_bound -= nonlocals
    local_bound -= globals_
    return assigned, local_bound, nonlocals, globals_


def _direct_nested_functions(node: ast.AST) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    nested: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    stack: list[ast.AST] = list(reversed(list(ast.iter_child_nodes(node))))
    while stack:
        cur = stack.pop()
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
            nested.append(cur)
            continue
        if isinstance(cur, ast.Lambda):
            continue
        stack.extend(reversed(list(ast.iter_child_nodes(cur))))
    return nested


def _collect_external_writes(scope_node: ast.Module | ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """收集子函数通过 `nonlocal`（函数作用域）或 `global`（模块作用域）写入当前作用域的变量名。"""
    written: set[str] = set()
    if isinstance(scope_node, ast.Module):
        for sub in ast.walk(scope_node):
            if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                assigned, _, _, globals_ = _scope_bound_names(sub)
                written.update(assigned & globals_)
        return written

    def _walk_nested(parent: ast.AST, shadowed: frozenset[str]) -> None:
        for child_fn in _direct_nested_functions(parent):
            assigned, local_bound, nonlocals, _ = _scope_bound_names(child_fn)
            for name in assigned & nonlocals:
                if name not in shadowed:
                    written.add(name)
            _walk_nested(child_fn, shadowed | local_bound)

    _walk_nested(scope_node, frozenset())
    return written


def _analyze_scope_bindings(
    scope_node: ast.Module | ast.FunctionDef | ast.AsyncFunctionDef,
    module_aliases: dict[str, str],
    local_aliases: dict[str, str],
) -> tuple[dict[int, dict[str, _VarState]], dict[int, dict[int, _VarState]], dict[str, _VarState]]:
    """按精确求值顺序与严格单调不动点追踪当前作用域内的变量状态（含逐实参状态、异常出口至 finally、nonlocal 与 lambda 体）。"""
    call_envs: dict[int, dict[str, _VarState]] = {}
    call_arg_states: dict[int, dict[int, _VarState]] = {}
    overall: dict[str, _VarState] = {}
    deferred_lambdas: list[tuple[ast.Lambda, dict[str, _VarState]]] = []
    exc_accumulators: list[dict[str, _VarState]] = []

    def _record_call(call: ast.Call, env: dict[str, _VarState], arg_states: dict[int, _VarState]) -> None:
        cid = id(call)
        prev_env = call_envs.get(cid)
        call_envs[cid] = dict(env) if prev_env is None else _join_env(prev_env, env)
        prev_args = call_arg_states.get(cid)
        call_arg_states[cid] = dict(arg_states) if prev_args is None else _join_arg_states(prev_args, arg_states)

    def _record_overall(name: str, state: _VarState) -> None:
        prev = overall.get(name)
        overall[name] = state if prev is None else _join_var(prev, state)

    def _snapshot_exc(env: dict[str, _VarState]) -> None:
        for idx, acc in enumerate(exc_accumulators):
            exc_accumulators[idx] = _join_env(acc, env)

    def _bind(env: dict[str, _VarState], name: str, state: _VarState) -> None:
        env[name] = state
        _record_overall(name, state)
        _snapshot_exc(env)

    def _bind_opaque(env: dict[str, _VarState], names: Sequence[str]) -> None:
        for name in names:
            _bind(env, name, _VarState())

    def _visit_expr(expr: ast.expr | None, env: dict[str, _VarState]) -> tuple[dict[str, _VarState], _VarState]:
        if expr is None:
            return env, _VarState()
        if isinstance(expr, ast.NamedExpr):
            env, state = _visit_expr(expr.value, env)
            _bind(env, expr.target.id, state)
            return env, state
        if isinstance(expr, ast.Name):
            return env, env.get(expr.id, _VarState())
        if isinstance(expr, ast.Call):
            env, _ = _visit_expr(expr.func, env)
            arg_states: dict[int, _VarState] = {}
            for arg in expr.args:
                env, st = _visit_expr(arg, env)
                arg_states[id(arg)] = st
            for kw in expr.keywords:
                env, st = _visit_expr(kw.value, env)
                arg_states[id(kw.value)] = st
            _record_call(expr, env, arg_states)
            if _is_mock_factory_expr(expr, module_aliases, local_aliases):
                return env, _VarState(may_be_mock=True)
            if (direct := _direct_core_class_call(expr, module_aliases, local_aliases)) is not None:
                return env, _VarState(core_classes=frozenset({direct}), provably_real_cls=direct)
            return env, _VarState()
        if isinstance(expr, ast.Lambda):
            # lambda 默认参数在定义点按顺序求值；体部留到作用域汇总后结合闭包状态与参数默认值一并分析
            param_names, defaults = _args_param_defaults(expr.args)
            param_default_states: dict[str, _VarState] = {}
            pos = [*expr.args.posonlyargs, *expr.args.args]
            if expr.args.defaults:
                for param, default in zip(pos[-len(expr.args.defaults) :], expr.args.defaults, strict=True):
                    env, default_state = _visit_expr(default, env)
                    param_default_states[param.arg] = default_state
            for param, default in zip(expr.args.kwonlyargs, expr.args.kw_defaults, strict=True):
                if default is not None:
                    env, default_state = _visit_expr(default, env)
                    param_default_states[param.arg] = default_state
            for name in param_names - set(defaults):
                param_default_states[name] = _VarState()
            deferred_lambdas.append((expr, param_default_states))
            return env, _VarState()
        if isinstance(expr, ast.IfExp):
            env, _ = _visit_expr(expr.test, env)
            body_env, body_state = _visit_expr(expr.body, dict(env))
            else_env, else_state = _visit_expr(expr.orelse, dict(env))
            return _join_env(body_env, else_env), _join_var(body_state, else_state)
        if isinstance(expr, ast.BoolOp):
            if not expr.values:
                return env, _VarState()
            env, joined_state = _visit_expr(expr.values[0], env)
            for val in expr.values[1:]:
                branch_env, branch_state = _visit_expr(val, dict(env))
                env = _join_env(env, branch_env)
                joined_state = _join_var(joined_state, branch_state)
            return env, joined_state
        if isinstance(expr, ast.Compare):
            env, _ = _visit_expr(expr.left, env)
            if expr.comparators:
                env, _ = _visit_expr(expr.comparators[0], env)
                for comp in expr.comparators[1:]:
                    branch_env, _ = _visit_expr(comp, dict(env))
                    env = _join_env(env, branch_env)
            return env, _VarState()
        if isinstance(expr, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            if expr.generators:
                env, _ = _visit_expr(expr.generators[0].iter, env)
                comp_env = dict(env)
                comp_locals: set[str] = set()
                for idx, gen in enumerate(expr.generators):
                    if idx > 0:
                        comp_env, _ = _visit_expr(gen.iter, comp_env)
                    for name in _target_names(gen.target):
                        comp_env[name] = _VarState()
                        comp_locals.add(name)
                    for cond in gen.ifs:
                        comp_env, _ = _visit_expr(cond, comp_env)
                for child in ast.iter_child_nodes(expr):
                    if isinstance(child, ast.expr):
                        comp_env, _ = _visit_expr(child, comp_env)
                for name in comp_locals:
                    if name in env:
                        comp_env[name] = env[name]
                    else:
                        comp_env.pop(name, None)
                env = _join_env(env, comp_env)
            return env, _VarState()
        for child in ast.iter_child_nodes(expr):
            if isinstance(child, ast.expr):
                env, _ = _visit_expr(child, env)
        return env, _VarState()

    def _visit_stmts(stmts: Sequence[ast.stmt], env: dict[str, _VarState]) -> dict[str, _VarState]:
        for stmt in stmts:
            _snapshot_exc(env)
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in stmt.decorator_list:
                    env, _ = _visit_expr(dec, env)
                for default in stmt.args.defaults:
                    env, _ = _visit_expr(default, env)
                for default in stmt.args.kw_defaults:
                    if default is not None:
                        env, _ = _visit_expr(default, env)
                continue
            if isinstance(stmt, ast.ClassDef):
                for dec in stmt.decorator_list:
                    env, _ = _visit_expr(dec, env)
                for base in stmt.bases:
                    env, _ = _visit_expr(base, env)
                for kw in stmt.keywords:
                    env, _ = _visit_expr(kw.value, env)
                continue
            if isinstance(stmt, ast.Assign):
                env, val_state = _visit_expr(stmt.value, env)
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        _bind(env, target.id, val_state)
                    else:
                        _bind_opaque(env, _target_names(target))
            elif isinstance(stmt, ast.AnnAssign):
                ann_cls = _annotation_core_class(stmt.annotation, module_aliases, local_aliases, allow_nullable=True)
                if stmt.value is not None:
                    env, val_state = _visit_expr(stmt.value, env)
                    if isinstance(stmt.target, ast.Name):
                        if ann_cls is not None and not val_state.core_classes:
                            val_state = _VarState(
                                may_be_mock=val_state.may_be_mock,
                                core_classes=frozenset({ann_cls}),
                                provably_real_cls=val_state.provably_real_cls,
                            )
                        _bind(env, stmt.target.id, val_state)
                elif isinstance(stmt.target, ast.Name) and ann_cls is not None:
                    existing = env.get(stmt.target.id, _VarState())
                    _bind(
                        env,
                        stmt.target.id,
                        _VarState(
                            may_be_mock=existing.may_be_mock,
                            core_classes=existing.core_classes | frozenset({ann_cls}),
                            provably_real_cls=existing.provably_real_cls,
                        ),
                    )
            elif isinstance(stmt, ast.AugAssign):
                env, _ = _visit_expr(stmt.value, env)
                if isinstance(stmt.target, ast.Name):
                    _bind(env, stmt.target.id, _VarState())
            elif isinstance(stmt, ast.If):
                env, _ = _visit_expr(stmt.test, env)
                then_env = _visit_stmts(stmt.body, dict(env))
                else_env = _visit_stmts(stmt.orelse, dict(env))
                env = _join_env(then_env, else_env)
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                env, _ = _visit_expr(stmt.iter, env)
                loop_env = dict(env)
                while True:
                    prev_env = dict(loop_env)
                    iter_env = dict(loop_env)
                    _bind_opaque(iter_env, _target_names(stmt.target))
                    body_out = _visit_stmts(stmt.body, iter_env)
                    loop_env = _join_env(prev_env, body_out)
                    if loop_env == prev_env:
                        break
                if stmt.orelse:
                    loop_env = _join_env(loop_env, _visit_stmts(stmt.orelse, dict(loop_env)))
                env = loop_env
            elif isinstance(stmt, ast.While):
                env, _ = _visit_expr(stmt.test, env)
                loop_env = dict(env)
                while True:
                    prev_env = dict(loop_env)
                    body_out = _visit_stmts(stmt.body, dict(loop_env))
                    body_out, _ = _visit_expr(stmt.test, body_out)
                    loop_env = _join_env(prev_env, body_out)
                    if loop_env == prev_env:
                        break
                if stmt.orelse:
                    loop_env = _join_env(loop_env, _visit_stmts(stmt.orelse, dict(loop_env)))
                env = loop_env
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    env, _ = _visit_expr(item.context_expr, env)
                    if item.optional_vars is not None:
                        _bind_opaque(env, _target_names(item.optional_vars))
                env = _visit_stmts(stmt.body, env)
            elif isinstance(stmt, (ast.Try, ast.TryStar)):
                pre = dict(env)
                exc_accumulators.append(dict(pre))
                try:
                    after_body = _visit_stmts(stmt.body, dict(pre))
                    _snapshot_exc(after_body)
                finally:
                    handler_in = exc_accumulators.pop()

                finally_exc_in = dict(handler_in)
                if stmt.orelse:
                    exc_accumulators.append(dict(after_body))
                    try:
                        normal_out = _visit_stmts(stmt.orelse, dict(after_body))
                        _snapshot_exc(normal_out)
                    finally:
                        finally_exc_in = _join_env(finally_exc_in, exc_accumulators.pop())
                else:
                    normal_out = after_body

                merged = normal_out
                for handler in stmt.handlers:
                    exc_accumulators.append(dict(handler_in))
                    try:
                        h_env = dict(handler_in)
                        if handler.name:
                            _bind(h_env, handler.name, _VarState())
                        h_out = _visit_stmts(handler.body, h_env)
                        _snapshot_exc(h_out)
                    finally:
                        finally_exc_in = _join_env(finally_exc_in, exc_accumulators.pop())
                    merged = _join_env(merged, h_out)

                if stmt.finalbody:
                    normal_after_finally = _visit_stmts(stmt.finalbody, dict(merged))
                    if finally_exc_in != merged:
                        _visit_stmts(stmt.finalbody, dict(finally_exc_in))
                    env = normal_after_finally
                else:
                    env = merged
            elif isinstance(stmt, ast.Match):
                env, _ = _visit_expr(stmt.subject, env)
                fallthrough = dict(env)
                has_wildcard = any(
                    isinstance(case.pattern, ast.MatchAs) and case.pattern.pattern is None and case.guard is None
                    for case in stmt.cases
                )
                merged: dict[str, _VarState] | None = None
                for case in stmt.cases:
                    c_env = dict(fallthrough)
                    _bind_opaque(c_env, _pattern_names(case.pattern))
                    if case.guard is not None:
                        c_env, _ = _visit_expr(case.guard, c_env)
                        fallthrough = _join_env(fallthrough, c_env)
                    c_out = _visit_stmts(case.body, c_env)
                    merged = c_out if merged is None else _join_env(merged, c_out)
                if not has_wildcard:
                    merged = fallthrough if merged is None else _join_env(merged, fallthrough)
                env = merged if merged is not None else fallthrough
            else:
                for child in ast.iter_child_nodes(stmt):
                    if isinstance(child, ast.expr):
                        env, _ = _visit_expr(child, env)
        return env

    init_env: dict[str, _VarState] = {}
    if isinstance(scope_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        _, param_defaults = _args_param_defaults(scope_node.args)
        for arg in (*scope_node.args.posonlyargs, *scope_node.args.args, *scope_node.args.kwonlyargs):
            core_cls = _annotation_core_class(arg.annotation, module_aliases, local_aliases, allow_nullable=True)
            non_null_cls = _annotation_core_class(arg.annotation, module_aliases, local_aliases, allow_nullable=False)
            default_expr = param_defaults.get(arg.arg)
            default_may_be_mock = False
            default_is_real = True
            if default_expr is not None:
                if _is_mock_factory_expr(default_expr, module_aliases, local_aliases):
                    default_may_be_mock = True
                    default_is_real = False
                elif (
                    non_null_cls is None
                    or _direct_core_class_call(default_expr, module_aliases, local_aliases) != non_null_cls
                ):
                    default_is_real = False
            provably_real = non_null_cls if (non_null_cls is not None and default_is_real) else None
            if core_cls is not None or default_may_be_mock:
                _bind(
                    init_env,
                    arg.arg,
                    _VarState(
                        may_be_mock=default_may_be_mock,
                        core_classes=frozenset({core_cls}) if core_cls is not None else frozenset(),
                        provably_real_cls=provably_real,
                    ),
                )

    _visit_stmts(scope_node.body, init_env)

    # 若子作用域通过 nonlocal / global 写入当前作用域变量，闭包读取不再满足单一真实实例证明
    for ext_name in _collect_external_writes(scope_node):
        _record_overall(ext_name, _VarState())

    # 分析当前作用域内直接定义的 lambda 体（支持嵌套 lambda），继承保守闭包环境与自身参数默认值状态
    idx = 0
    while idx < len(deferred_lambdas):
        lam, param_states = deferred_lambdas[idx]
        idx += 1
        lam_env = dict(overall)
        lam_env.update(param_states)
        _visit_expr(lam.body, lam_env)

    return call_envs, call_arg_states, overall


def _is_parameterless_lambda(node: ast.expr) -> bool:
    if not isinstance(node, ast.Lambda):
        return False
    args = node.args
    return not (args.posonlyargs or args.args or args.kwonlyargs or args.vararg or args.kwarg)


def _is_eager_provably_real_expr(
    expr: ast.expr,
    *,
    expected_cls: str,
    env: dict[str, _VarState],
    call_arg_states: dict[int, _VarState],
    module_aliases: dict[str, str],
    local_aliases: dict[str, str],
) -> bool:
    if (recorded := call_arg_states.get(id(expr))) is not None:
        return recorded.provably_real_cls == expected_cls and not recorded.may_be_mock
    expr = _unwrap_named_expr(expr)
    if _direct_core_class_call(expr, module_aliases, local_aliases) == expected_cls:
        return True
    if isinstance(expr, ast.Name):
        st = env.get(expr.id, _VarState())
        return st.provably_real_cls == expected_cls and not st.may_be_mock
    return False


def _is_provably_real_core_getter_replacement(
    node: ast.Call,
    *,
    expected_cls: str,
    is_unittest_patch: bool,
    is_patch_object: bool,
    env: dict[str, _VarState],
    call_arg_states: dict[int, _VarState],
    overall_env: dict[str, _VarState],
    module_aliases: dict[str, str],
    local_aliases: dict[str, str],
) -> bool:
    """严格白名单：仅当核心单例 getter 替换可静态证明返回目标真实核心实例（`ProjectManager` / `GenerationQueue`）时放行。"""
    repl_lambda: ast.Lambda | None = None
    if is_unittest_patch:
        if _kw_arg(node, "side_effect") is not None:
            return False
        new_callable_pos = 7 if is_patch_object else 6
        if _kw_arg(node, "new_callable") is not None or len(node.args) > new_callable_pos:
            return False
        has_unpacking = any(isinstance(a, ast.Starred) for a in node.args) or any(
            kw.arg is None for kw in node.keywords
        )
        rv = _kw_arg(node, "return_value")
        new_pos = 2 if is_patch_object else 1
        has_explicit_new = _kw_arg(node, "new") is not None or len(node.args) > new_pos
        if rv is not None and not has_explicit_new and not has_unpacking:
            return _is_eager_provably_real_expr(
                rv,
                expected_cls=expected_cls,
                env=env,
                call_arg_states=call_arg_states,
                module_aliases=module_aliases,
                local_aliases=local_aliases,
            )
        repl = _patch_replacement_expr(node, is_unittest_patch=True, is_patch_object=is_patch_object)
        if repl is None or not _is_parameterless_lambda(repl):
            return False
        assert isinstance(repl, ast.Lambda)
        repl_lambda = repl
    else:
        repl = _patch_replacement_expr(node, is_unittest_patch=False, is_patch_object=False)
        if repl is None or not _is_parameterless_lambda(repl):
            return False
        assert isinstance(repl, ast.Lambda)
        repl_lambda = repl

    target_expr = repl_lambda.body
    if _direct_core_class_call(target_expr, module_aliases, local_aliases) == expected_cls:
        return True
    if isinstance(target_expr, ast.Name):
        # 无参闭包延迟读取外层变量：须同时满足调用点与整个外层作用域均无非真实/mock/nonlocal 重赋
        st_now = env.get(target_expr.id, _VarState())
        st_all = overall_env.get(target_expr.id, _VarState())
        return (
            st_now.provably_real_cls == expected_cls
            and not st_now.may_be_mock
            and st_all.provably_real_cls == expected_cls
            and not st_all.may_be_mock
        )
    return False


def _scan_integration_private_imports(rel: str, tree: ast.Module) -> list[Violation]:
    """零基线红线：tests/integration/ 禁止导入生产模块私有符号或私有子模块（`from lib.i18n import _` 单字符翻译函数除外）。"""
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
        elif isinstance(node, ast.Import):
            findings.extend(
                Violation(
                    "INTEG-PRIVATE-IMPORT",
                    rel,
                    node.lineno,
                    f"tests/integration/ 禁止导入生产模块私有符号 `{alias.name}`；改经公开入口或领域契约验证",
                    alias.name,
                )
                for alias in node.names
                if alias.name.startswith(PRODUCTION_PREFIXES)
                and any(_is_private_attr(seg) for seg in alias.name.split(".")[1:])
            )
    return findings


def _collect_scoped_functions(
    node: ast.AST,
    enclosing_cls: str | None = None,
    enclosing_aliases: dict[str, str] | None = None,
) -> list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, str | None, dict[str, str]]]:
    outer_aliases = enclosing_aliases or {}
    out: list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, str | None, dict[str, str]]] = []
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.ClassDef):
            out.extend(_collect_scoped_functions(child, enclosing_cls=child.name, enclosing_aliases=outer_aliases))
        elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fn_aliases = {**outer_aliases, **alias_map_from(child)}
            out.append((child, enclosing_cls, fn_aliases))
            out.extend(_collect_scoped_functions(child, enclosing_cls=enclosing_cls, enclosing_aliases=fn_aliases))
        else:
            out.extend(_collect_scoped_functions(child, enclosing_cls=enclosing_cls, enclosing_aliases=outer_aliases))
    return out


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

    call_contexts: dict[
        int, tuple[dict[str, str], dict[str, _VarState], dict[int, _VarState], dict[str, _VarState], str | None]
    ] = {}
    mod_call_envs, mod_call_args, mod_overall = _analyze_scope_bindings(tree, module_aliases, {})
    for cid, cenv in mod_call_envs.items():
        call_contexts[cid] = ({}, cenv, mod_call_args.get(cid, {}), mod_overall, None)

    for fn, owner_cls, local_aliases in _collect_scoped_functions(tree):
        fn_call_envs, fn_call_args, fn_overall = _analyze_scope_bindings(fn, module_aliases, local_aliases)
        for cid, cenv in fn_call_envs.items():
            call_contexts[cid] = (local_aliases, cenv, fn_call_args.get(cid, {}), fn_overall, owner_cls)

    findings: list[Violation] = []
    if is_integration:
        findings.extend(_scan_integration_private_imports(rel, tree))

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        local_aliases, env, arg_states, overall_env, owner_cls = call_contexts.get(id(node), ({}, {}, {}, {}, None))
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
                    node, env, arg_states, owner_cls, module_aliases, local_aliases, binder_specs=binder_specs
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
        receiver_core_classes: frozenset[str] = frozenset()
        if receiver_expr is not None:
            recorded = arg_states.get(id(receiver_expr))
            if recorded is not None and recorded.core_classes:
                receiver_core_classes = recorded.core_classes
            elif not isinstance(receiver_expr, (ast.Name, ast.NamedExpr)):
                receiver_root = (dotted(receiver_expr) or "").split(".")[0]
                if receiver_root:
                    receiver_core_classes = env.get(receiver_root, _VarState()).core_classes
        if _has_valid_io_fault_exemption(
            comment_lines,
            node,
            resolved=resolved,
            receiver_core_classes=receiver_core_classes,
            is_unittest_patch=is_unittest_patch,
            is_patch_object=is_patch_object,
            raising_funcs=raising_funcs,
        ):
            continue
        hits_core_class = any(seg in CORE_BUSINESS_COLLABORATORS for seg in segments) or any(
            seg in CORE_BUSINESS_COLLABORATORS for seg in canonical_segments
        )
        hits_core_instance = bool(receiver_core_classes)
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
            env=env,
            call_arg_states=arg_states,
            overall_env=overall_env,
            module_aliases=module_aliases,
            local_aliases=local_aliases,
        )
        if hits_core_class or hits_core_instance or hits_core_getter_mock:
            if hits_core_instance and explicit_attr:
                target_label = f"{'|'.join(sorted(receiver_core_classes))}.{explicit_attr}"
            else:
                target_label = resolved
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
