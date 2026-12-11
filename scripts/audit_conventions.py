#!/usr/bin/env python3
"""仓库约定中可机械判定的部分：散文规则一旦能被脚本判定，就迁到这里并从文档删除。

- STANDARDS-*：`docs/standards/*.md` 的 frontmatter `paths` 是规范适用路径的唯一真相源；
  `CODING_STANDARDS.md` 的索引表与 `.coderabbit.yaml` 的 `filePatterns` 都由它生成。
- DEPENDABOT-GROUP：每个直接依赖都要落进 `.github/dependabot.yml` 中一个具名分组，
  只命中兜底分组（`patterns: ["*"]`）说明新增依赖时漏了归组。
- TOOL-VERSION：actionlint / zizmor 在 pre-commit 与 CI workflow 中的版本一致。
- SUPPRESSION-REASON：行内豁免注释（`noqa`、`pyright: ignore`、`type: ignore`、`deptry: ignore`、
  `zizmor: ignore`、`eslint-disable`、knip 的 `@public`）在同一行写明理由。
- BUNDLED-FFMPEG：产品代码不出现值恰为 `"ffmpeg"`/`"ffprobe"` 的字符串常量。ffmpeg 随包分发、不查 PATH
  （ADR 0095），只经 `lib/infra/ffmpeg.py` 查找。
- PRIVATE-IMPORT：`from <本仓模块> import _name` 不允许，被别的模块用到的符号取公开名。`from m import 公开名 as _别名`、
  gettext 的 `_`、dunder 与私有子模块不算。
- HARD-DELETE：lib、server 与子包中每处删除文件的调用（`unlink`、`rmdir`、`rmtree`、`os.remove`，含作为回调传出的
  删除方法）在所在语句行尾或上一行写 `# hard-delete: <类别> -- 理由`。项目数据只能经项目回收站删除（ADR 0107），
  没有“项目数据”类别：这类删除改走回收站，不能靠标注放行。
- TEST-PATCHED-NAME：tests 下不在导入时按名字绑定根 conftest 替换的模块属性（目录查询的出厂快照读取与生命周期的
  「今天」）。收集期绑定的是替换前的函数，用例会绕过 fixture 读到出厂快照或真实日期；在用例里经模块属性取用。
- MEDIA-BACKEND-RETRY-DECORATOR：媒体后端不自行声明重试装饰器（如 `@with_retry_async`），也不导入按异常文本子串
  判定的 `should_retry`。提交重试由 `lib/backends/backend_runtime.py` 的 `submit_post` / `submit_sdk` 单层承担，
  取件重试走 `poll_with_retry` / `with_artifact_retry`。
- SDK-CLIENT-FACTORY：媒体后端不绕过共享工厂直接实例化生成用 SDK 客户端（`AsyncOpenAI` / `OpenAI` / `genai.Client`
  / `xai_sdk.AsyncClient` 等），统一经对应 `*_shared.py` 工厂创建并关闭 SDK 内建重试。

`--check` 以 `规则号 file:line 修复指引` 列出全部命中，非零即退出码 1；
`--fix` 重新生成索引表与 CodeRabbit 映射后再检查其余规则。
"""

import argparse
import ast
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tokenize
import tomllib
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
STANDARDS_DIR = Path("docs/standards")
STANDARDS_INDEX = Path("CODING_STANDARDS.md")
CODERABBIT_CONFIG = Path(".coderabbit.yaml")
DEPENDABOT_CONFIG = Path(".github/dependabot.yml")
PRE_COMMIT_CONFIG = Path(".pre-commit-config.yaml")
CI_WORKFLOW = Path(".github/workflows/test.yml")

INDEX_START, INDEX_END = "<!-- standards-index:start -->", "<!-- standards-index:end -->"
CODERABBIT_START, CODERABBIT_END = "# standards:start", "# standards:end"


@dataclass(frozen=True)
class Violation:
    rule: str
    path: Path
    line: int
    guidance: str

    def render(self) -> str:
        return f"{self.rule} {self.path.as_posix()}:{self.line} {self.guidance}"


@dataclass(frozen=True)
class Standard:
    path: Path
    paths: tuple[str, ...]

    @property
    def rel(self) -> str:
        return self.path.as_posix()


def _frontmatter(text: str) -> object:
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---\n", 4)
    if end == -1:
        return None
    return yaml.safe_load(text[4:end])


def load_standards(root: Path, out: list[Violation]) -> list[Standard]:
    standards: list[Standard] = []
    for abs_path in sorted((root / STANDARDS_DIR).glob("*.md")):
        path = abs_path.relative_to(root)
        meta = _frontmatter(abs_path.read_text(encoding="utf-8"))
        paths = meta.get("paths") if isinstance(meta, dict) else None
        if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and p for p in paths):
            out.append(
                Violation(
                    "STANDARDS-FRONTMATTER",
                    path,
                    1,
                    "文件开头补 YAML frontmatter，`paths` 列出本规范适用的源码 glob（至少一项）",
                )
            )
            continue
        standards.append(Standard(path, tuple(paths)))
    return standards


def render_index(standards: list[Standard]) -> str:
    rows = ["| 规范 | 适用路径 |", "|---|---|"]
    for s in standards:
        globs = ", ".join(f"`{p}`" for p in s.paths)
        rows.append(f"| [`{s.rel}`]({s.rel}) | {globs} |")
    return "\n".join(rows)


def render_coderabbit(standards: list[Standard], indent: str) -> str:
    lines: list[str] = []
    for s in standards:
        lines.append(f'{indent}- files: "{s.rel}"')
        lines.append(f'{indent}  applyTo: "{",".join(s.paths)}"')
    return "\n".join(lines)


def _replace_block(text: str, start: str, end: str, body: str) -> str | None:
    """把 start/end 标记行之间的内容换成 body；任一标记缺失时返回 None。"""
    lines = text.split("\n")
    try:
        i = next(n for n, line in enumerate(lines) if line.strip() == start)
        j = next(n for n, line in enumerate(lines) if line.strip() == end and n > i)
    except StopIteration:
        return None
    return "\n".join([*lines[: i + 1], *([body] if body else []), *lines[j:]])


def _marker_indent(text: str, marker: str) -> str:
    for line in text.split("\n"):
        if line.strip() == marker:
            return line[: len(line) - len(line.lstrip())]
    return ""


def check_generated_blocks(root: Path, standards: list[Standard], fix: bool, out: list[Violation]) -> None:
    targets = [
        (STANDARDS_INDEX, INDEX_START, INDEX_END, "STANDARDS-INDEX", lambda _text: render_index(standards)),
        (
            CODERABBIT_CONFIG,
            CODERABBIT_START,
            CODERABBIT_END,
            "STANDARDS-CODERABBIT",
            lambda text: render_coderabbit(standards, _marker_indent(text, CODERABBIT_START)),
        ),
    ]
    for path, start, end, rule, render in targets:
        text = (root / path).read_text(encoding="utf-8")
        expected = _replace_block(text, start, end, render(text))
        if expected is None:
            out.append(Violation(rule, path, 1, f"缺少生成区标记 `{start}` / `{end}`，补回这两行"))
        elif expected != text:
            if fix:
                (root / path).write_text(expected, encoding="utf-8")
            else:
                line = next(n for n, row in enumerate(text.split("\n"), 1) if row.strip() == start)
                out.append(
                    Violation(
                        rule,
                        path,
                        line,
                        "与 docs/standards/*.md 的 frontmatter 不一致，运行 `uv run python scripts/audit_conventions.py --fix`",
                    )
                )


def _line_of(root: Path, path: Path, needle: str) -> int:
    for n, line in enumerate((root / path).read_text(encoding="utf-8").split("\n"), 1):
        if needle in line:
            return n
    return 1


def _requirement_name(spec: str) -> str:
    return re.split(r"[\s<>=!~;\[@]", spec, maxsplit=1)[0]


def _is_catch_all(group: dict[str, object]) -> bool:
    return group.get("patterns") == ["*"] and "dependency-type" not in group


def _matches(name: str, patterns: object) -> bool:
    return isinstance(patterns, list) and any(fnmatchcase(name.lower(), str(p).lower()) for p in patterns)


def _named_group_for(name: str, development: bool, groups: dict[str, dict[str, object]]) -> str | None:
    for group_name, group in groups.items():
        if _is_catch_all(group):
            continue
        dep_type = group.get("dependency-type")
        if dep_type == "development" and not development:
            continue
        if dep_type == "production" and development:
            continue
        if _matches(name, group.get("exclude-patterns")):
            continue
        if _matches(name, group.get("patterns")):
            return group_name
    return None


def _ecosystem_groups(config: dict[str, object], ecosystem: str, directory: str) -> dict[str, dict[str, object]]:
    updates = config.get("updates")
    assert isinstance(updates, list)
    for update in updates:
        if update.get("package-ecosystem") == ecosystem and update.get("directory") == directory:
            groups = update.get("groups") or {}
            assert isinstance(groups, dict)
            return groups
    return {}


def check_dependabot_groups(root: Path, out: list[Violation]) -> None:
    config = yaml.safe_load((root / DEPENDABOT_CONFIG).read_text(encoding="utf-8"))
    guidance = "只落进 `.github/dependabot.yml` 的兜底分组，把它加进语义对应的具名分组"

    pyproject_path = Path("pyproject.toml")
    pyproject = tomllib.loads((root / pyproject_path).read_text(encoding="utf-8"))
    workspace_members = {
        name
        for name, source in pyproject.get("tool", {}).get("uv", {}).get("sources", {}).items()
        if source.get("workspace")
    }
    member_globs = pyproject.get("tool", {}).get("uv", {}).get("workspace", {}).get("members", [])
    pyproject_paths: list[Path] = [pyproject_path]
    seen_pyprojects: set[Path] = {pyproject_path}
    for pattern in (*member_globs, "packages/*"):
        if not isinstance(pattern, str):
            continue
        for member_dir in sorted(root.glob(pattern)):
            candidate = member_dir / "pyproject.toml"
            if candidate.is_file():
                rel_candidate = candidate.relative_to(root)
                if rel_candidate not in seen_pyprojects:
                    seen_pyprojects.add(rel_candidate)
                    pyproject_paths.append(rel_candidate)

    groups = _ecosystem_groups(config, "uv", "/")
    for manifest_rel in pyproject_paths:
        manifest_data = (
            pyproject
            if manifest_rel == pyproject_path
            else tomllib.loads((root / manifest_rel).read_text(encoding="utf-8"))
        )
        python_deps = [(_requirement_name(s), False) for s in manifest_data.get("project", {}).get("dependencies", [])]
        for specs in manifest_data.get("project", {}).get("optional-dependencies", {}).values():
            python_deps += [(_requirement_name(s), False) for s in specs if isinstance(s, str)]
        for specs in manifest_data.get("dependency-groups", {}).values():
            python_deps += [(_requirement_name(s), True) for s in specs if isinstance(s, str)]
        for name, development in python_deps:
            if name in workspace_members or _named_group_for(name, development, groups):
                continue
            out.append(
                Violation(
                    "DEPENDABOT-GROUP",
                    manifest_rel,
                    _line_of(root, manifest_rel, f'"{name}'),
                    f"`{name}` {guidance}",
                )
            )

    for package_dir in ("frontend", "website"):
        manifest_path = Path(package_dir) / "package.json"
        manifest = json.loads((root / manifest_path).read_text(encoding="utf-8"))
        groups = _ecosystem_groups(config, "npm", f"/{package_dir}")
        deps = [(n, False) for n in manifest.get("dependencies", {})]
        deps += [(n, True) for n in manifest.get("devDependencies", {})]
        for name, development in deps:
            if _named_group_for(name, development, groups):
                continue
            out.append(
                Violation(
                    "DEPENDABOT-GROUP",
                    manifest_path,
                    _line_of(root, manifest_path, f'"{name}"'),
                    f"`{name}` {guidance}",
                )
            )


def check_tool_versions(root: Path, out: list[Violation]) -> None:
    pre_commit = yaml.safe_load((root / PRE_COMMIT_CONFIG).read_text(encoding="utf-8"))
    revs = {
        str(repo.get("repo", "")).rstrip("/").rsplit("/", 1)[-1]: str(repo.get("rev", "")).removeprefix("v")
        for repo in pre_commit.get("repos", [])
    }
    workflow = (root / CI_WORKFLOW).read_text(encoding="utf-8")
    tools = [
        ("actionlint", revs.get("actionlint"), r"rhysd/actionlint@\S+\s+#\s*v?([\w.]+)"),
        ("zizmor", revs.get("zizmor-pre-commit"), r"zizmor@v?([\w.]+)"),
    ]
    for tool, pre_commit_version, pattern in tools:
        match = re.search(pattern, workflow)
        if pre_commit_version is None or match is None:
            out.append(
                Violation(
                    "TOOL-VERSION",
                    CI_WORKFLOW,
                    1,
                    f"找不到 {tool} 的版本声明，更新本脚本的匹配规则或补回 pre-commit / workflow 中的声明",
                )
            )
            continue
        if match.group(1) != pre_commit_version:
            line = workflow[: match.start()].count("\n") + 1
            out.append(
                Violation(
                    "TOOL-VERSION",
                    CI_WORKFLOW,
                    line,
                    f"{tool} 版本 {match.group(1)} 与 .pre-commit-config.yaml 的 {pre_commit_version} 不一致，两处同步升级",
                )
            )


SUPPRESSION_SKIP_DIRS = frozenset(
    {
        ".git",
        ".afk",
        ".venv",
        ".worktrees",
        ".claude",
        ".agents",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".docusaurus",
        "dist",
        "build",
        "coverage",
        "projects",
        "vertex_keys",
    }
)
PY_SUFFIXES = frozenset({".py", ".pyi"})
JS_SUFFIXES = frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"})
YAML_SUFFIXES = frozenset({".yml", ".yaml"})

_PY_DIRECTIVE = re.compile(r"#\s*(?:noqa\b(?::\s*[\w, ]+)?|(?P<tool>pyright|type|deptry):\s*ignore(?:\[[^\]]*\])?)")
_ESLINT_DIRECTIVE = re.compile(r"(?://|/\*)\s*eslint-disable(?:-next-line|-line)?\b")
_KNIP_PUBLIC = re.compile(r"(?:/\*\*|^\s*\*)(?:(?!\*/)[^@])*@public\b")
_ZIZMOR_DIRECTIVE = re.compile(r"#\s*zizmor:\s*ignore(?:\[[^\]]*\])?")


def _suppression_files(root: Path) -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SUPPRESSION_SKIP_DIRS)
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.suffix in PY_SUFFIXES | JS_SUFFIXES | YAML_SUFFIXES:
                yield path


def _python_suppressions(rel: Path, source: str, out: list[Violation]) -> None:
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except tokenize.TokenError, SyntaxError:
        return
    for token in tokens:
        if token.type != tokenize.COMMENT:
            continue
        directives = list(_PY_DIRECTIVE.finditer(token.string))
        if not directives:
            continue
        last = directives[-1]
        rest = token.string[last.end() :]
        if last["tool"] is None:
            if re.match(r"\s*--\s*\S", rest):
                continue
            guidance = "`# noqa: <规则>` 后接 ` -- 理由`，写明这里为什么是工具误报"
        else:
            if re.match(r"\s*#\s*\S", rest):
                continue
            guidance = f"`# {last['tool']}: ignore[<规则>]` 后接 `  # 理由`，写明这里为什么是工具误报"
        out.append(Violation("SUPPRESSION-REASON", rel, token.start[0], guidance))


def _inside_literal_or_comment(line: str, start: int, end: int, *, yaml: bool) -> bool:
    """指令文本是否只是同一行的字面量或注释正文，而非真实指令。

    字面量要求起点前的引号未闭合、且同一引号在指令之后闭合；起点前已进入行注释或未闭合的块注释时为注释正文。
    判断偏向报告：无法确认是字面量时（正则字面量里的引号、跨行模板字符串、YAML 块标量）按真实指令检查。
    """
    quotes = "\"'" if yaml else "\"'`"
    quote: str | None = None
    i = 0
    while i < start:
        c = line[i]
        if quote is not None:
            if c == "\\" and not (yaml and quote == "'"):
                i += 1
            elif c == quote:
                quote = None
        elif c in quotes:
            quote = c
        elif yaml:
            if c == "#" and (i == 0 or line[i - 1].isspace()):
                return True
        elif line.startswith("//", i):
            return True
        elif line.startswith("/*", i):
            close = line.find("*/", i + 2)
            if close < 0:
                return True
            i = close + 1
        i += 1
    return quote is not None and quote in line[end:]


def _text_suppressions(rel: Path, source: str, out: list[Violation]) -> None:
    yaml = rel.suffix in YAML_SUFFIXES
    if yaml:
        checks = [(_ZIZMOR_DIRECTIVE, r"\S", "`# zizmor: ignore[<规则>]` 后接理由，写明这里为什么是工具误报")]
    else:
        checks = [
            (
                _ESLINT_DIRECTIVE,
                r"\s--\s*\S",
                "`eslint-disable*` 指令的规则名后接 ` -- 理由`，写明这里为什么是工具误报",
            ),
            (_KNIP_PUBLIC, r"\S", "`@public` 后接理由，写明这个导出为什么要保留"),
        ]
    for n, line in enumerate(source.split("\n"), 1):
        for pattern, reason, guidance in checks:
            for match in pattern.finditer(line):
                if _inside_literal_or_comment(line, match.start(), match.end(), yaml=yaml):
                    continue
                rest = line[match.end() :].split("*/", 1)[0]
                if not re.search(reason, rest):
                    out.append(Violation("SUPPRESSION-REASON", rel, n, guidance))
                    break


def check_suppression_reasons(root: Path, out: list[Violation]) -> None:
    for path in _suppression_files(root):
        rel = path.relative_to(root)
        try:
            source = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if path.suffix in PY_SUFFIXES:
            _python_suppressions(rel, source, out)
        else:
            _text_suppressions(rel, source, out)


FFMPEG_SCAN_GLOBS = ("lib/**/*.py", "server/**/*.py", "packages/*/src/**/*.py", "agent_runtime_profile/**/*.py")
FFMPEG_FINDERS = frozenset({Path("lib/infra/ffmpeg.py")})
_FFMPEG_NAMES = frozenset({"ffmpeg", "ffprobe"})


def check_bundled_ffmpeg(root: Path, out: list[Violation]) -> None:
    files = sorted({p for pattern in FFMPEG_SCAN_GLOBS for p in root.glob(pattern)})
    for path in files:
        rel = path.relative_to(root)
        if rel in FFMPEG_FINDERS:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError, UnicodeDecodeError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and node.value in _FFMPEG_NAMES:
                guidance = (
                    f"不按名字 {node.value!r} 查找可执行文件：ffmpeg 随包分发、不查 PATH（ADR 0095），"
                    "调用 ffmpeg 用 lib.infra.ffmpeg 的 ffmpeg_executable()；ffprobe 不随包，媒体探测用 lib.infra.media_probe"
                )
                out.append(Violation("BUNDLED-FFMPEG", rel, node.lineno, guidance))


PRIVATE_IMPORT_SCAN_GLOBS = ("lib/**/*.py", "server/**/*.py", "scripts/**/*.py", "packages/*/src/**/*.py")


def _is_private_name(name: str) -> bool:
    return name.startswith("_") and name != "_" and not (name.startswith("__") and name.endswith("__"))


def check_private_imports(root: Path, out: list[Violation]) -> None:
    source_roots = [root, *sorted(root.glob("packages/*/src"))]

    def is_local_module(dotted: str) -> bool:
        parts = dotted.replace(".", "/")
        return any((r / f"{parts}.py").is_file() or (r / parts / "__init__.py").is_file() for r in source_roots)

    for path in sorted({p for pattern in PRIVATE_IMPORT_SCAN_GLOBS for p in root.glob(pattern)}):
        rel = path.relative_to(root)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError, UnicodeDecodeError:
            continue
        source_root = next(r for r in source_roots[::-1] if path.is_relative_to(r))
        package = list(path.relative_to(source_root).parent.parts)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            base = package[: len(package) - (node.level - 1)] if node.level else []
            module = ".".join([*base, *([node.module] if node.module else [])])
            if not module or not is_local_module(module):
                continue
            for alias in node.names:
                if _is_private_name(alias.name) and not is_local_module(f"{module}.{alias.name}"):
                    guidance = (
                        f"`{alias.name}` 是 `{module}` 的私有名：把它在定义处改成公开名 `{alias.name.lstrip('_')}`，"
                        "同步更新调用点与 tests 里的引用和 patch 目标"
                    )
                    out.append(Violation("PRIVATE-IMPORT", rel, node.lineno, guidance))


HARD_DELETE_SCAN_GLOBS = ("lib/**/*.py", "server/**/*.py", "packages/*/src/**/*.py")
HARD_DELETE_EXEMPT: frozenset[Path] = frozenset(
    {Path("lib/project/project_trash.py"), Path("lib/project/deleted_projects.py")}
)
HARD_DELETE_CATEGORIES = {
    "temp": "本流程自己创建的临时、暂存文件",
    "rollback": "失败时撤销未完成的写入",
    "derived": "可由账本或其他源数据重新生成的派生文件",
    "infra": "锁、缓存、数据库、日志、迁移备份等基础设施文件",
    "out-of-scope": "项目数据之外的文件（全局资产库、用户记忆、应用配置、供应商数据等）",
}
_HARD_DELETE_TAG = re.compile(r"#\s*hard-delete:\s*(?P<category>[\w-]*)(?P<rest>.*)")
_ANY_DELETE_ATTRS = frozenset({"unlink", "rmdir", "rmtree"})
_OS_DELETE_ATTRS = frozenset({"remove", "removedirs"})


_OS_MODULES = frozenset({"os", "aiofiles.os"})
_DELETE_MODULES = _OS_MODULES | {"shutil"}


@dataclass(frozen=True)
class _DeleteBindings:
    """模块的导入绑定：能裸调的删除函数名，以及指向 ``os`` / ``aiofiles.os`` 的模块名。"""

    functions: frozenset[str]
    os_modules: frozenset[str]


def _delete_bindings(tree: ast.AST) -> _DeleteBindings:
    functions = {"rmtree"}
    os_modules = {"os"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in _DELETE_MODULES:
            functions.update(
                alias.asname or alias.name for alias in node.names if alias.name in _ANY_DELETE_ATTRS | _OS_DELETE_ATTRS
            )
        elif isinstance(node, ast.Import):
            os_modules.update(alias.asname for alias in node.names if alias.name in _OS_MODULES and alias.asname)
    return _DeleteBindings(frozenset(functions), frozenset(os_modules))


def _is_delete_ref(node: ast.AST, bindings: _DeleteBindings) -> bool:
    if not isinstance(node, ast.Name | ast.Attribute) or not isinstance(node.ctx, ast.Load):
        return False
    if isinstance(node, ast.Name):
        return node.id in bindings.functions
    if node.attr in _ANY_DELETE_ATTRS:
        return True
    base = node.value
    is_os = (isinstance(base, ast.Name) and base.id in bindings.os_modules) or (
        isinstance(base, ast.Attribute) and base.attr == "os"
    )
    return node.attr in _OS_DELETE_ATTRS and is_os


def _delete_spans(tree: ast.AST) -> list[tuple[int, int, int]]:
    """每处删除调用或作为回调传出的删除方法：(报告行, 区间首行, 区间末行)。

    区间取所在的简单语句，格式化器把长语句拆成多行后，行尾标注落在其中任一行都算数。
    """
    calls = {id(n.func): n for n in ast.walk(tree) if isinstance(n, ast.Call)}
    statements: dict[int, ast.stmt] = {}
    for stmt in ast.walk(tree):
        if isinstance(stmt, ast.stmt) and not hasattr(stmt, "body") and not hasattr(stmt, "cases"):
            statements.update((id(child), stmt) for child in ast.walk(stmt))
    spans: list[tuple[int, int, int]] = []
    bindings = _delete_bindings(tree)
    for node in ast.walk(tree):
        if isinstance(node, (ast.expr, ast.stmt)) and _is_delete_ref(node, bindings):
            outer: ast.expr | ast.stmt = statements.get(id(node)) or calls.get(id(node)) or node
            spans.append((node.lineno, outer.lineno, outer.end_lineno or outer.lineno))
    return sorted(spans)


def _hard_delete_tags(source: str) -> tuple[dict[int, re.Match[str]], set[int]]:
    """标注所在行，以及其中独占一行的标注（作用于下一行开始的语句）。"""
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except tokenize.TokenError, SyntaxError:
        return {}, set()
    tags: dict[int, re.Match[str]] = {}
    standalone: set[int] = set()
    for token in tokens:
        if token.type == tokenize.COMMENT and (match := _HARD_DELETE_TAG.search(token.string)):
            tags[token.start[0]] = match
            if token.line.lstrip().startswith("#"):
                standalone.add(token.start[0])
    return tags, standalone


def check_hard_deletes(root: Path, out: list[Violation]) -> None:
    categories = "、".join(f"`{c}`" for c in HARD_DELETE_CATEGORIES)
    for path in sorted({p for pattern in HARD_DELETE_SCAN_GLOBS for p in root.glob(pattern)}):
        rel = path.relative_to(root)
        if rel in HARD_DELETE_EXEMPT:
            continue
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
        except SyntaxError, UnicodeDecodeError:
            continue
        tags, standalone = _hard_delete_tags(source)
        covered: set[int] = set()
        for line, start, end in _delete_spans(tree):
            lines = [start - 1, *range(start, end + 1)] if start - 1 in standalone else range(start, end + 1)
            covered.update(lines)
            tag = next((tags[n] for n in lines if n in tags), None)
            if tag is None:
                guidance = (
                    f"删除文件要标注类别：在所在语句行尾或上一行写 `# hard-delete: <类别> -- 理由`，类别取 {categories}；"
                    "项目数据的删除应进项目回收站（docs/adr/0107）"
                )
            elif tag["category"] == "pending-trash":
                guidance = (
                    "`pending-trash` 已退役：项目数据只能经项目回收站删除（docs/adr/0107），"
                    "把这处删除改为移入回收站（lib/project/project_trash.py），不要用标注放行"
                )
            elif tag["category"] not in HARD_DELETE_CATEGORIES:
                guidance = f"`hard-delete` 类别 `{tag['category']}` 不存在，取 {categories}"
            elif not re.match(r"\s*--\s*\S", tag["rest"]):
                guidance = "`# hard-delete: <类别>` 后接 ` -- 理由`，写明这次删除为什么属于该类别"
            else:
                continue
            out.append(Violation("HARD-DELETE", rel, line, guidance))
        orphan = "这行没有删除调用，`hard-delete` 标注随删除调用一起移走或删掉"
        out.extend(Violation("HARD-DELETE", rel, line, orphan) for line in sorted(tags.keys() - covered))


TEST_SCAN_GLOBS = ("tests/**/*.py",)
#: 根 conftest 的 autouse fixture 经替换模块属性固定的函数（``tests/catalog_support.py`` 的
#: ``install_catalog``、``set_catalog_today``）。导入时按名字绑定的是替换前的函数，用例因此绕过 fixture。
ROOT_FIXTURE_PATCHED = {
    "lib.catalog.query": frozenset({"factory_snapshot"}),
    "lib.catalog.lifecycle": frozenset({"utc_today"}),
}
ROOT_FIXTURE_PATCHED_EXEMPT = frozenset({Path("tests/integration/lib/catalog/test_factory_snapshot.py")})


def _dotted_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted_name(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def _patched_module_bindings(tree: ast.Module) -> dict[str, str]:
    """导入时绑定的名字 → 被替换模块或其父包的全名（``import m``、``import m as q``、``from pkg import m [as q]``）。

    只看导入时执行的语句：函数体内的导入是局部名，不改变模块与类体里同名的绑定。
    """
    targets = {".".join(m.split(".")[:n]) for m in ROOT_FIXTURE_PATCHED for n in range(1, m.count(".") + 2)}
    bound: dict[str, str] = {}
    for node in _evaluated_at_import(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname and alias.name in targets:
                    bound[alias.asname] = alias.name
                elif not alias.asname and alias.name.split(".")[0] in targets:
                    bound[alias.name.split(".")[0]] = alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                full = f"{node.module}.{alias.name}"
                if full in targets:
                    bound[alias.asname or alias.name] = full
    return bound


def _resolve_module(owner: str, bound: dict[str, str]) -> str | None:
    head, _, rest = owner.partition(".")
    if head not in bound:
        return None
    return f"{bound[head]}.{rest}" if rest else bound[head]


def _evaluated_at_import(tree: ast.Module) -> Iterator[ast.AST]:
    """导入模块时就求值的节点：模块与类体的语句、装饰器、参数默认值；不进入函数体与 lambda 体。"""
    stack: list[ast.AST] = list(tree.body)
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            defaults = [*node.args.defaults, *(d for d in node.args.kw_defaults if d is not None)]
            stack.extend([*getattr(node, "decorator_list", []), *defaults])
        else:
            stack.extend(ast.iter_child_nodes(node))


def check_root_fixture_patched_names(root: Path, out: list[Violation]) -> None:
    for path in sorted({p for pattern in TEST_SCAN_GLOBS for p in root.glob(pattern)}):
        rel = path.relative_to(root)
        if rel in ROOT_FIXTURE_PATCHED_EXEMPT:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError, UnicodeDecodeError:
            continue
        bound = _patched_module_bindings(tree)
        found: list[Violation] = []
        for node in _evaluated_at_import(tree):
            hits: list[tuple[str, str]] = []
            lineno = 1
            if isinstance(node, ast.ImportFrom) and not node.level and node.module in ROOT_FIXTURE_PATCHED:
                lineno = node.lineno
                names = ROOT_FIXTURE_PATCHED[node.module]
                hits = [(node.module, a.name) for a in node.names if a.name in names or a.name == "*"]
            elif isinstance(node, ast.Attribute):
                lineno = node.lineno
                owner = _dotted_name(node.value)
                module = _resolve_module(owner, bound) if owner else None
                if module in ROOT_FIXTURE_PATCHED and node.attr in ROOT_FIXTURE_PATCHED[module]:
                    hits = [(module, node.attr)]
            for module, name in hits:
                package, leaf = module.rsplit(".", 1)
                shown = "被替换的函数" if name == "*" else f"`{name}`"
                guidance = (
                    f"导入时就绑定了 `{module}` 的{shown}：根 conftest 在用例开始时才替换这个模块属性，"
                    "导入时绑定的是替换前的真实函数，用例因此读到出厂快照或真实日期。"
                    f"在用例或 fixture 里经模块属性取用（`from {package} import {leaf}` 后在函数体内写 `{leaf}.<名字>`），"
                    "换数据或日期用 tests/catalog_support.py 的装入函数"
                )
                found.append(Violation("TEST-PATCHED-NAME", rel, lineno, guidance))
        out.extend(sorted(found, key=lambda v: v.line))


MEDIA_BACKEND_SCAN_GLOBS = (
    "lib/backends/image_backends/**/*.py",
    "lib/backends/video_backends/**/*.py",
    "lib/backends/audio_backends/**/*.py",
    "lib/backends/kling_backend_base.py",
    "lib/custom_provider/**/*.py",
)

_RETRY_DECORATOR_SOURCES = frozenset({"lib.infra.retry", "lib.backends.gemini_shared"})
_FORBIDDEN_RETRY_IMPORTS = frozenset({"with_retry_async", "should_retry"})
_FORBIDDEN_RETRY_TARGETS = frozenset(
    f"{source}.{symbol}" for source in _RETRY_DECORATOR_SOURCES for symbol in _FORBIDDEN_RETRY_IMPORTS
)
_SDK_FACTORY_EXEMPT = frozenset({Path("lib/custom_provider/discovery.py")})

_SDK_CLIENT_CONSTRUCTORS: dict[str, tuple[frozenset[str], str]] = {
    "openai": (frozenset({"AsyncOpenAI", "OpenAI"}), "lib.backends.openai_shared.create_openai_client"),
    "google.genai": (frozenset({"Client"}), "lib.backends.gemini_shared.create_gemini_client"),
    "xai_sdk": (frozenset({"AsyncClient", "Client"}), "lib.backends.grok_shared.create_grok_client"),
    "anthropic": (frozenset({"AsyncAnthropic", "Anthropic"}), "共享客户端工厂（并显式关闭 max_retries）"),
}


def _import_source(node: ast.ImportFrom, rel: Path) -> str:
    if not node.level:
        return node.module or ""
    package = rel.parts[: -node.level]
    return ".".join((*package, node.module) if node.module else package)


_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


type _ImportBindings = tuple[dict[str, str], dict[str, str]]


def _resolve_import_bindings(tree: ast.Module, rel: Path) -> Iterator[tuple[ast.AST, dict[str, str], dict[str, str]]]:
    """Visit expressions under their lexical imports. Definition headers run in the enclosing scope."""

    def visit(
        body: list[ast.stmt], inherited: _ImportBindings, enclosing_function: _ImportBindings | None = None
    ) -> Iterator[tuple[ast.AST, dict[str, str], dict[str, str]]]:
        modules, symbols = (inherited[0].copy(), inherited[1].copy())
        nodes: list[ast.AST] = list(body)
        for node in nodes:
            if isinstance(node, _SCOPE_NODES):
                nodes.extend(child for child in ast.iter_child_nodes(node) if not isinstance(child, ast.stmt))
            else:
                nodes.extend(ast.iter_child_nodes(node))
            if isinstance(node, ast.Import):
                for alias in node.names:
                    head = alias.name.split(".")[0]
                    symbols.pop(alias.asname or head, None)
                    modules[alias.asname or head] = alias.name if alias.asname else head
            elif isinstance(node, ast.ImportFrom):
                source = _import_source(node, rel)
                for alias in node.names:
                    if alias.name != "*":
                        local = alias.asname or alias.name
                        modules[local] = symbols[local] = f"{source}.{alias.name}"

        for node in nodes:
            yield node, modules, symbols
            if isinstance(node, _SCOPE_NODES):
                parent = (modules, symbols) if enclosing_function is None else enclosing_function
                yield from visit(node.body, parent, parent if isinstance(node, ast.ClassDef) else None)

    yield from visit(tree.body, ({}, {}))


def _resolve_expr_target(expr: ast.expr, modules: dict[str, str], symbols: dict[str, str]) -> str | None:
    dotted = _dotted_name(expr)
    if dotted is None:
        return None
    if "." not in dotted:
        return symbols.get(dotted)
    head, _, rest = dotted.partition(".")
    base = modules.get(head)
    return f"{base}.{rest}" if base else None


def check_media_backend_retry_decorators(root: Path, out: list[Violation]) -> None:
    guidance = (
        "媒体后端不得声明重试装饰器或按异常文本子串判断重试：提交重试由 lib.backends.backend_runtime 的 "
        "submit_post / submit_sdk 单层承担，取件使用 poll_with_retry / with_artifact_retry"
    )
    for path in sorted({p for pattern in MEDIA_BACKEND_SCAN_GLOBS for p in root.glob(pattern)}):
        rel = path.relative_to(root)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError, UnicodeDecodeError:
            continue
        reported_lines: set[int] = set()
        found: list[Violation] = []
        for node, modules, symbols in _resolve_import_bindings(tree, rel):
            if isinstance(node, ast.ImportFrom) and _import_source(node, rel) in _RETRY_DECORATOR_SOURCES:
                for alias in node.names:
                    if alias.name in _FORBIDDEN_RETRY_IMPORTS and node.lineno not in reported_lines:
                        reported_lines.add(node.lineno)
                        found.append(Violation("MEDIA-BACKEND-RETRY-DECORATOR", rel, node.lineno, guidance))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    target_expr = dec.func if isinstance(dec, ast.Call) else dec
                    target = _resolve_expr_target(target_expr, modules, symbols)
                    raw_name = _dotted_name(target_expr) or ""
                    leaf = (target or raw_name).rsplit(".", 1)[-1]
                    if (
                        target in _FORBIDDEN_RETRY_TARGETS or leaf.startswith("with_retry")
                    ) and dec.lineno not in reported_lines:
                        reported_lines.add(dec.lineno)
                        found.append(Violation("MEDIA-BACKEND-RETRY-DECORATOR", rel, dec.lineno, guidance))
            elif isinstance(node, ast.Attribute):
                target = _resolve_expr_target(node, modules, symbols)
                if target in _FORBIDDEN_RETRY_TARGETS and node.lineno not in reported_lines:
                    reported_lines.add(node.lineno)
                    found.append(Violation("MEDIA-BACKEND-RETRY-DECORATOR", rel, node.lineno, guidance))
        out.extend(sorted(found, key=lambda v: v.line))


def _sdk_factory_for_target(target: str | None) -> tuple[str, str] | None:
    if not target or "." not in target:
        return None
    module, _, cls_name = target.rpartition(".")
    spec = _SDK_CLIENT_CONSTRUCTORS.get(module)
    if spec is None:
        return None
    classes, factory = spec
    if cls_name in classes:
        return target, factory
    return None


def check_sdk_client_factories(root: Path, out: list[Violation]) -> None:
    for path in sorted({p for pattern in MEDIA_BACKEND_SCAN_GLOBS for p in root.glob(pattern)}):
        rel = path.relative_to(root)
        if rel in _SDK_FACTORY_EXEMPT:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError, UnicodeDecodeError:
            continue
        found: list[Violation] = []
        for node, modules, symbols in _resolve_import_bindings(tree, rel):
            if not isinstance(node, ast.Call):
                continue
            candidates: list[ast.expr] = [node.func]
            func_target = _resolve_expr_target(node.func, modules, symbols)
            if func_target == "functools.partial" and node.args:
                candidates.append(node.args[0])
            for candidate in candidates:
                matched = _sdk_factory_for_target(_resolve_expr_target(candidate, modules, symbols))
                if matched is not None:
                    sdk_cls, factory = matched
                    guidance = f"不要绕过工厂直接实例化 `{sdk_cls}`：统一经 `{factory}` 创建客户端以关闭 SDK 内建重试"
                    found.append(Violation("SDK-CLIENT-FACTORY", rel, node.lineno, guidance))
                    break
        out.extend(sorted(found, key=lambda v: v.line))


_BASELINE_RATCHET_FILES = (
    "scripts/audit_tests_baseline.json",
    "frontend/.dependency-cruiser-known-violations.json",
)


def _git_merge_base(root: Path) -> str | None:
    git_bin = shutil.which("git")
    if git_bin is None or not (root / ".git").exists():
        return None
    candidates: list[str] = []
    if base_ref := os.environ.get("GITHUB_BASE_REF", "").strip():
        candidates.extend((f"origin/{base_ref}", base_ref))
    candidates.extend(("origin/main", "main"))
    for ref in candidates:
        res = subprocess.run(
            (git_bin, "merge-base", ref, "HEAD"),
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    return None


def _git_show_file(root: Path, rev: str, rel: str) -> str | None:
    git_bin = shutil.which("git")
    if git_bin is None:
        return None
    res = subprocess.run(
        (git_bin, "show", f"{rev}:{rel}"),
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return res.stdout if res.returncode == 0 else None


def _depcruise_counts(raw: object) -> Counter[str]:
    if not isinstance(raw, list):
        return Counter()
    counts: Counter[str] = Counter()
    for item in raw:
        if not isinstance(item, dict):
            continue
        rule = item.get("rule")
        rule_name = rule.get("name", "") if isinstance(rule, dict) else ""
        counts[f"{rule_name}: {item.get('from', '')} -> {item.get('to', '')}"] += 1
    return counts


def check_baseline_ratchets(root: Path, out: list[Violation]) -> None:
    """只减不增基线棘轮：对比 git merge-base，禁止新增条目或调大计数（首次引入基线时放行）。"""
    merge_base = _git_merge_base(root)
    if merge_base is None:
        return

    for rel_str in _BASELINE_RATCHET_FILES:
        current_path = root / rel_str
        if not current_path.is_file():
            continue
        base_text = _git_show_file(root, merge_base, rel_str)
        if base_text is None:
            continue
        rel = Path(rel_str)
        try:
            base_data = json.loads(base_text)
            cur_data = json.loads(current_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if rel_str.endswith("audit_tests_baseline.json"):
            base_entries = base_data.get("entries", {}) if isinstance(base_data, dict) else {}
            cur_entries = cur_data.get("entries", {}) if isinstance(cur_data, dict) else {}
            if not isinstance(base_entries, dict) or not isinstance(cur_entries, dict):
                continue
            for key, raw_count in sorted(cur_entries.items()):
                cur_count = int(raw_count)
                base_count = int(base_entries.get(key, 0))
                if key not in base_entries:
                    out.append(Violation("BASELINE-GROWTH", rel, 1, f"禁止向只减不增基线新增条目 `{key}`"))
                elif cur_count > base_count:
                    out.append(
                        Violation(
                            "BASELINE-GROWTH",
                            rel,
                            1,
                            f"禁止调大只减不增基线条目 `{key}`（{base_count} → {cur_count}）",
                        )
                    )
        else:
            base_counts = _depcruise_counts(base_data)
            cur_counts = _depcruise_counts(cur_data)
            for key, cur_count in sorted(cur_counts.items()):
                base_count = base_counts.get(key, 0)
                if cur_count > base_count:
                    out.append(
                        Violation(
                            "BASELINE-GROWTH",
                            rel,
                            1,
                            f"禁止向只减不增前端依赖基线新增或增加条目 `{key}`（{base_count} → {cur_count}）",
                        )
                    )


def audit(root: Path = ROOT, *, fix: bool = False) -> list[Violation]:
    out: list[Violation] = []
    standards = load_standards(root, out)
    check_generated_blocks(root, standards, fix, out)
    check_dependabot_groups(root, out)
    check_tool_versions(root, out)
    check_suppression_reasons(root, out)
    check_bundled_ffmpeg(root, out)
    check_private_imports(root, out)
    check_hard_deletes(root, out)
    check_root_fixture_patched_names(root, out)
    check_media_backend_retry_decorators(root, out)
    check_sdk_client_factories(root, out)
    check_baseline_ratchets(root, out)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="列出全部违规，有违规时退出码 1")
    mode.add_argument("--fix", action="store_true", help="重新生成规范索引与 CodeRabbit 映射，再检查其余规则")
    args = parser.parse_args(argv)
    violations = audit(ROOT, fix=args.fix)
    for violation in violations:
        print(violation.render())
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
