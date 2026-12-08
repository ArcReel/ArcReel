#!/usr/bin/env python3
"""静态审计测试目录的确定性结构护栏（stdlib-only，只用 `ast`）。

零基线结构护栏：PARSE-FAIL、CONFTEST-IMPORT、FIXTURE-OVERRIDE、CONFTEST-SHADOW、
NAME-SPLIT、FE-TESTS-DIR。

只减不增红线（Wave 2 #4413 存量登记于 `scripts/audit_tests_baseline.json`）：
- PRIVATE-PATCH：拦截 patch / patch.object / monkeypatch.setattr|delattr 私有符号（含实例级私有属性）
- INTEG-CORE-MOCK：`tests/integration/` 禁止 mock 核心业务协作者；存储与外部 IO 边界天然放行，
  适配器边界定向故障注入可用 `# audit-tests: io-fault-injection -- <理由>` 显式豁免
- BASELINE-STALE：基线条目已修复或计数下降时必须同步删减
"""

import argparse
import ast
import json
import re
import sys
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


def _resolve_target(target: str, module_aliases: dict[str, str], local_aliases: dict[str, str]) -> str:
    head, sep, tail = target.partition(".")
    base = local_aliases.get(head) or module_aliases.get(head)
    return f"{base}{sep}{tail}" if base is not None else target


def _is_private_attr(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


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
    node: ast.Call, mp_aliases: dict[str, list[tuple[int, int]]]
) -> tuple[str, str | None, ast.expr | None, bool] | None:
    """提取 patch 调用，返回 (raw_target, explicit_attr, receiver_expr, is_unittest_patch)。"""
    name = call_name(node)
    if name is None:
        return None
    if name in PATCH_OBJECT_FUNCS:
        receiver_expr = node.args[0] if node.args else _kw_arg(node, "target")
        attr = const_str(node.args[1] if len(node.args) >= 2 else _kw_arg(node, "attribute"))
        if receiver_expr is None or not attr:
            return None
        return f"{dotted(receiver_expr) or ast.unparse(receiver_expr)}.{attr}", attr, receiver_expr, True
    if name in PATCH_FUNCS:
        literal = const_str(node.args[0] if node.args else _kw_arg(node, "target"))
        return (literal, None, None, True) if literal else None
    receiver, _, method = name.rpartition(".")
    in_alias = any(start <= node.lineno <= end for start, end in mp_aliases.get(receiver, ()))
    if method in MONKEYPATCH_SETTERS and ("monkeypatch" in receiver or in_alias):
        target_expr = node.args[0] if node.args else _kw_arg(node, "target")
        if target_expr is None:
            return None
        if (literal := const_str(target_expr)) is not None:
            return literal, None, None, False
        attr = const_str(node.args[1] if len(node.args) >= 2 else _kw_arg(node, "name"))
        if not attr:
            return None
        return f"{dotted(target_expr) or ast.unparse(target_expr)}.{attr}", attr, target_expr, False
    return None


def _is_mock_replacement(node: ast.Call, *, is_unittest_patch: bool) -> bool:
    if any(isinstance(sub, ast.Name) and sub.id in MOCK_FACTORIES for sub in ast.walk(node)):
        return True
    if not is_unittest_patch:
        return False
    has_explicit = len(node.args) >= (3 if call_name(node) in PATCH_OBJECT_FUNCS else 2) or any(
        kw.arg in {"new", "return_value", "side_effect", "wraps"} for kw in node.keywords
    )
    return not has_explicit


def _has_io_fault_exemption(lines: Sequence[str], node: ast.Call) -> bool:
    start, end = max(1, node.lineno), min(len(lines), node.end_lineno or node.lineno)
    return any(IO_FAULT_EXEMPT_RE.search(lines[idx - 1]) for idx in range(start, end + 1))


def _local_core_instances(fn: ast.AST) -> dict[str, str]:
    var_types: dict[str, str] = {}
    for sub in ast.walk(fn):
        if isinstance(sub, ast.Assign) and isinstance(sub.value, ast.Call):
            cls_name = (dotted(sub.value.func) or "").split(".")[-1]
            if cls_name in CORE_BUSINESS_COLLABORATORS:
                for target in sub.targets:
                    if isinstance(target, ast.Name):
                        var_types[target.id] = cls_name
        elif isinstance(sub, ast.AnnAssign) and isinstance(sub.target, ast.Name) and isinstance(sub.value, ast.Call):
            cls_name = (dotted(sub.value.func) or "").split(".")[-1]
            if cls_name in CORE_BUSINESS_COLLABORATORS:
                var_types[sub.target.id] = cls_name
    return var_types


def _scan_patches(rel: str, tree: ast.Module, lines: Sequence[str], *, is_integration: bool) -> list[Violation]:
    module_aliases = alias_map_from(tree)
    mp_aliases = _monkeypatch_context_aliases(tree)
    enclosing_aliases: dict[int, dict[str, str]] = {}
    enclosing_core_vars: dict[int, dict[str, str]] = {}

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            local_aliases, core_vars = alias_map_from(node), _local_core_instances(node)
            start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            for ln in range(start, (node.end_lineno or node.lineno) + 1):
                enclosing_aliases.setdefault(ln, local_aliases)
                enclosing_core_vars.setdefault(ln, core_vars)

    findings: list[Violation] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        extracted = _extract_patch_call(node, mp_aliases)
        if extracted is None:
            continue
        raw_target, explicit_attr, receiver_expr, is_unittest_patch = extracted
        resolved = _resolve_target(raw_target, module_aliases, enclosing_aliases.get(node.lineno, {}))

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

        if not is_integration or _has_io_fault_exemption(lines, node):
            continue

        segments = resolved.split(".")
        core_vars = enclosing_core_vars.get(node.lineno, {})
        receiver_root = (dotted(receiver_expr) or "").split(".")[0] if receiver_expr is not None else ""
        hits_core_class = any(seg in CORE_BUSINESS_COLLABORATORS for seg in segments)
        hits_core_instance = bool(receiver_root and receiver_root in core_vars)
        hits_core_getter_mock = bool(segments and segments[-1] in CORE_SINGLETON_GETTERS) and _is_mock_replacement(
            node, is_unittest_patch=is_unittest_patch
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


def apply_baseline(violations: Sequence[Violation], baseline: dict[str, int]) -> list[Violation]:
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
            active.append(Violation("BASELINE-STALE", DEFAULT_BASELINE_FILE, 1, msg, key))
    return sorted(active, key=lambda v: (v.rule, v.path, v.line))


def audit(
    root: Path,
    tests_dirs: Sequence[Path],
    frontend_src: Path | None = None,
    baseline_path: Path | None = None,
) -> list[Violation]:
    py_files = [(path, tests_dir) for tests_dir in tests_dirs for path in sorted(tests_dir.rglob("*.py"))]
    parsed: list[tuple[Path, ast.Module]] = []
    raw_violations: list[Violation] = []

    for path, tests_dir in py_files:
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            raw_violations.append(
                Violation("PARSE-FAIL", rel, exc.lineno or 1, f"SyntaxError: {exc.msg}；测试文件无法解析，先修复语法")
            )
            continue
        parsed.append((path, tree))
        rel_to_tests = path.relative_to(tests_dir)
        is_integration = bool(rel_to_tests.parts and rel_to_tests.parts[0] == "integration")
        raw_violations.extend(_scan_patches(rel, tree, text.splitlines(), is_integration=is_integration))

    raw_violations.extend(_scan_shared_facilities(root, parsed))
    frontend_files = _frontend_test_files(frontend_src) if frontend_src and frontend_src.is_dir() else []
    raw_violations.extend(_scan_file_shape(root, [p for p, _ in py_files] + frontend_files))
    raw_violations.extend(_scan_frontend_layout(root, frontend_files))
    return apply_baseline(raw_violations, load_baseline(baseline_path))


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
