import json
from pathlib import Path

import pytest

from scripts.audit_conventions import audit

_STANDARD = """---
paths:
  - "lib/**"
  - "server/**"
---

# 后端
"""

_INDEX = """# Coding Standards

<!-- standards-index:start -->
<!-- standards-index:end -->
"""

_CODERABBIT = """knowledge_base:
  code_guidelines:
    filePatterns:
      # standards:start
      # standards:end
"""

_DEPENDABOT = """version: 2
updates:
  - package-ecosystem: "uv"
    directory: "/"
    groups:
      web:
        patterns:
          - "fastapi"
      dev-dependencies:
        patterns:
          - "pytest*"
      all-other:
        patterns:
          - "*"
  - package-ecosystem: "npm"
    directory: "/frontend"
    groups:
      react:
        patterns:
          - "react"
      dev-dependencies:
        dependency-type: "development"
        patterns:
          - "*"
      all-other:
        patterns:
          - "*"
  - package-ecosystem: "npm"
    directory: "/website"
    groups:
      all-other:
        patterns:
          - "*"
"""

_PYPROJECT = """[project]
name = "demo"
dependencies = [
    "fastapi>=0.1",
    "demo-core",
]

[dependency-groups]
dev = [
    "pytest>=9",
]

[tool.uv.sources]
demo-core = { workspace = true }
"""

_PRE_COMMIT = """repos:
  - repo: https://github.com/rhysd/actionlint
    rev: v1.7.12
    hooks:
      - id: actionlint
  - repo: https://github.com/zizmorcore/zizmor-pre-commit
    rev: v1.29.0
    hooks:
      - id: zizmor
"""

_WORKFLOW = """jobs:
  workflow-static:
    steps:
      - uses: docker://rhysd/actionlint@sha256:abc # v1.7.12
      - run: uvx zizmor@1.29.0 --offline .
"""


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """最小仓库：各项约定都满足，生成区为空待 `--fix` 填充。"""
    _write(tmp_path, "docs/standards/backend.md", _STANDARD)
    _write(tmp_path, "CODING_STANDARDS.md", _INDEX)
    _write(tmp_path, ".coderabbit.yaml", _CODERABBIT)
    _write(tmp_path, ".github/dependabot.yml", _DEPENDABOT)
    _write(tmp_path, "pyproject.toml", _PYPROJECT)
    _write(tmp_path, ".pre-commit-config.yaml", _PRE_COMMIT)
    _write(tmp_path, ".github/workflows/test.yml", _WORKFLOW)
    _write(
        tmp_path,
        "frontend/package.json",
        json.dumps({"dependencies": {"react": "^19"}, "devDependencies": {"vitest": "^3"}}),
    )
    _write(tmp_path, "website/package.json", json.dumps({}))
    audit(tmp_path, fix=True)
    return tmp_path


def _rules(root: Path) -> list[tuple[str, str]]:
    return [(v.rule, v.path.as_posix()) for v in audit(root)]


def test_fix_generates_index_and_coderabbit_mapping_from_frontmatter(repo: Path) -> None:
    assert audit(repo) == []
    index = (repo / "CODING_STANDARDS.md").read_text(encoding="utf-8")
    assert "| [`docs/standards/backend.md`](docs/standards/backend.md) | `lib/**`, `server/**` |" in index
    coderabbit = (repo / ".coderabbit.yaml").read_text(encoding="utf-8")
    assert '      - files: "docs/standards/backend.md"\n        applyTo: "lib/**,server/**"\n' in coderabbit


def test_frontmatter_change_without_regeneration_is_reported(repo: Path) -> None:
    _write(repo, "docs/standards/backend.md", _STANDARD.replace('  - "server/**"\n', ""))

    assert _rules(repo) == [("STANDARDS-INDEX", "CODING_STANDARDS.md"), ("STANDARDS-CODERABBIT", ".coderabbit.yaml")]


def test_standard_without_paths_is_reported_and_left_out_of_index(repo: Path) -> None:
    _write(repo, "docs/standards/general.md", "# 通用\n")

    violations = audit(repo, fix=True)

    assert [(v.rule, v.path.as_posix()) for v in violations] == [("STANDARDS-FRONTMATTER", "docs/standards/general.md")]
    assert "general.md" not in (repo / "CODING_STANDARDS.md").read_text(encoding="utf-8")


def test_missing_generation_markers_are_reported(repo: Path) -> None:
    _write(repo, ".coderabbit.yaml", "knowledge_base: {}\n")

    assert _rules(repo) == [("STANDARDS-CODERABBIT", ".coderabbit.yaml")]


def test_dependency_matching_only_the_catch_all_group_is_reported_at_its_declaration(repo: Path) -> None:
    _write(repo, "pyproject.toml", _PYPROJECT.replace('    "demo-core",\n', '    "demo-core",\n    "httpx2>=2.12",\n'))
    _write(repo, "frontend/package.json", json.dumps({"dependencies": {"react": "^19", "zustand": "^5"}}, indent=2))

    violations = audit(repo)

    assert [(v.rule, v.path.as_posix(), v.line) for v in violations] == [
        ("DEPENDABOT-GROUP", "pyproject.toml", 6),
        ("DEPENDABOT-GROUP", "frontend/package.json", 4),
    ]
    assert "`httpx2`" in violations[0].guidance
    assert "`zustand`" in violations[1].guidance


def test_dependency_excluded_from_its_named_group_is_reported(repo: Path) -> None:
    _write(
        repo,
        ".github/dependabot.yml",
        _DEPENDABOT.replace(
            '          - "pytest*"\n', '          - "pytest*"\n        exclude-patterns:\n          - "pytest-xdist"\n'
        ),
    )
    _write(
        repo, "pyproject.toml", _PYPROJECT.replace('    "demo-core",\n', '    "demo-core",\n    "pytest-xdist>=3",\n')
    )

    assert _rules(repo) == [("DEPENDABOT-GROUP", "pyproject.toml")]


def test_development_group_does_not_cover_production_dependencies(repo: Path) -> None:
    _write(repo, "frontend/package.json", json.dumps({"dependencies": {"vitest": "^3"}}))

    assert _rules(repo) == [("DEPENDABOT-GROUP", "frontend/package.json")]


def test_workspace_package_pyproject_dependencies_must_belong_to_named_dependabot_group(repo: Path) -> None:
    _write(
        repo,
        "packages/demo-core/pyproject.toml",
        '[project]\nname = "demo-core"\ndependencies = [\n    "fastapi>=0.100",\n    "unmapped-pkg>=1.0",\n]\n'
        '[project.optional-dependencies]\nextra = [\n    "unmapped-opt>=1.0",\n]\n'
        '[dependency-groups]\ndev = [\n    "pytest>=9",\n    "unmapped-dev>=1.0",\n]\n',
    )

    violations = audit(repo)

    assert [(v.rule, v.path.as_posix(), v.line) for v in violations] == [
        ("DEPENDABOT-GROUP", "packages/demo-core/pyproject.toml", 5),
        ("DEPENDABOT-GROUP", "packages/demo-core/pyproject.toml", 9),
        ("DEPENDABOT-GROUP", "packages/demo-core/pyproject.toml", 14),
    ]
    assert "`unmapped-pkg`" in violations[0].guidance
    assert "`unmapped-opt`" in violations[1].guidance
    assert "`unmapped-dev`" in violations[2].guidance


def test_tool_version_drift_between_pre_commit_and_workflow_is_reported(repo: Path) -> None:
    _write(repo, ".github/workflows/test.yml", _WORKFLOW.replace("zizmor@1.29.0", "zizmor@1.30.0"))

    violations = audit(repo)

    assert [(v.rule, v.line) for v in violations] == [("TOOL-VERSION", 5)]
    assert "1.30.0" in violations[0].guidance
    assert "1.29.0" in violations[0].guidance


def test_unrecognised_tool_declaration_is_reported_instead_of_passing(repo: Path) -> None:
    _write(repo, ".github/workflows/test.yml", "jobs: {}\n")

    assert [v.rule for v in audit(repo)] == ["TOOL-VERSION", "TOOL-VERSION"]


def _suppression_lines(root: Path) -> list[tuple[str, int]]:
    return [(v.path.as_posix(), v.line) for v in audit(root) if v.rule == "SUPPRESSION-REASON"]


def test_python_suppression_without_same_line_reason_is_reported(repo: Path) -> None:
    _write(
        repo,
        "lib/demo.py",
        """import os  # noqa: F401
import sys  # noqa: F401 -- 理由
a: int = ""  # type: ignore[assignment]
b: int = ""  # type: ignore[assignment]  # 理由
c = os.nope  # pyright: ignore[reportAttributeAccessIssue]
d = os.nope  # pyright: ignore[reportAttributeAccessIssue]  # 理由
import foo  # deptry: ignore[DEP001]
import bar  # deptry: ignore[DEP001]  # 理由
# 理由写在上一行不算
e: int = ""  # type: ignore[assignment]
s = "# noqa: F401"
""",
    )

    assert _suppression_lines(repo) == [("lib/demo.py", n) for n in (1, 3, 5, 7, 10)]


def test_frontend_and_workflow_suppressions_without_reason_are_reported(repo: Path) -> None:
    _write(
        repo,
        "frontend/src/demo.tsx",
        """// eslint-disable-next-line react-hooks/set-state-in-effect
// eslint-disable-next-line react-hooks/set-state-in-effect -- mount-only 初始化
/* eslint-disable react-hooks/refs */
/* eslint-disable react-hooks/refs -- 理由 */
{/* eslint-disable-next-line react-hooks/refs */}
{/* eslint-disable-next-line react-hooks/refs -- 理由 */}
/** @public */
/** @public 供外部 Agent skill 动态导入 */
/* eslint-enable react-hooks/refs */
""",
    )
    _write(
        repo,
        ".github/workflows/demo.yml",
        """on: # zizmor: ignore[dangerous-triggers]
  push:
jobs: # zizmor: ignore[excessive-permissions]  # 理由
""",
    )

    assert _suppression_lines(repo) == [
        (".github/workflows/demo.yml", 1),
        ("frontend/src/demo.tsx", 1),
        ("frontend/src/demo.tsx", 3),
        ("frontend/src/demo.tsx", 5),
        ("frontend/src/demo.tsx", 7),
    ]


def test_every_directive_comment_on_a_line_is_checked(repo: Path) -> None:
    _write(
        repo,
        "frontend/src/pair.ts",
        """/* eslint-disable-next-line no-alert -- 理由 */ /* eslint-disable-next-line no-console */
/* eslint-disable-next-line no-alert -- 理由 */ /* eslint-disable-next-line no-console -- 理由 */
""",
    )

    assert _suppression_lines(repo) == [("frontend/src/pair.ts", 1)]


def test_directive_text_inside_string_literals_is_not_a_suppression(repo: Path) -> None:
    _write(
        repo,
        "frontend/src/sample.ts",
        """const a = "// eslint-disable-next-line no-console";
const b = '/* eslint-disable no-console */';
const c = `/** @public */`;
/* 注释 */ const d = "// eslint-disable-next-line no-console";
foo("it's"); // eslint-disable-line no-console
const quote = /"/; console.log(quote); // eslint-disable-line no-console
""",
    )
    _write(
        repo,
        ".github/workflows/sample.yml",
        """sample: "# zizmor: ignore[dangerous-triggers]"
other: 'it''s # zizmor: ignore[dangerous-triggers]'
on: # zizmor: ignore[dangerous-triggers]
""",
    )

    assert _suppression_lines(repo) == [
        (".github/workflows/sample.yml", 3),
        ("frontend/src/sample.ts", 5),
        ("frontend/src/sample.ts", 6),
    ]


def test_dependency_and_build_directories_are_not_scanned(repo: Path) -> None:
    _write(repo, "frontend/node_modules/pkg/index.js", "// eslint-disable-next-line no-console\n")
    _write(repo, ".venv/lib/site.py", "import os  # noqa: F401\n")

    assert _suppression_lines(repo) == []


def _ffmpeg_hits(root: Path) -> list[tuple[str, int]]:
    return [(v.path.as_posix(), v.line) for v in audit(root) if v.rule == "BUNDLED-FFMPEG"]


def test_bare_ffmpeg_executable_name_in_product_code_is_reported(repo: Path) -> None:
    _write(
        repo, "server/render.py", 'import subprocess\nsubprocess.run(["ffmpeg", "-i", "a.mp4"])\nNOTE = "ffmpeg 渲染"\n'
    )
    _write(repo, "packages/demo/src/demo/probe.py", 'CMD = ("ffprobe", "-v")\n')

    assert _ffmpeg_hits(repo) == [("packages/demo/src/demo/probe.py", 1), ("server/render.py", 2)]


def test_ffmpeg_finder_module_and_tests_are_not_scanned(repo: Path) -> None:
    _write(repo, "lib/infra/ffmpeg.py", 'NAME = "ffmpeg"\n')
    _write(repo, "tests/unit/test_render.py", 'CMD = ["ffmpeg"]\n')

    assert _ffmpeg_hits(repo) == []


def _private_import_hits(root: Path) -> list[tuple[str, int]]:
    return [(v.path.as_posix(), v.line) for v in audit(root) if v.rule == "PRIVATE-IMPORT"]


def test_importing_a_private_name_from_another_repo_module_is_reported(repo: Path) -> None:
    _write(repo, "lib/retry.py", "def _should_retry(exc): ...\n")
    _write(repo, "lib/backend.py", "from lib.retry import _should_retry\n")
    _write(repo, "packages/demo/src/demo/source.py", "def _check(): ...\n")
    _write(repo, "packages/demo/src/demo/generate.py", "from .source import _check\n")
    _write(repo, "lib/pkg/__init__.py", "def _helper(): ...\n")
    _write(repo, "lib/pkg/user.py", "from . import _helper\n")

    assert _private_import_hits(repo) == [
        ("lib/backend.py", 1),
        ("lib/pkg/user.py", 1),
        ("packages/demo/src/demo/generate.py", 1),
    ]


def test_importing_a_private_submodule_is_allowed(repo: Path) -> None:
    _write(repo, "server/routers/__init__.py", "")
    _write(repo, "server/routers/_validators.py", "def check(): ...\n")
    _write(repo, "server/routers/files.py", "from . import _validators\n")
    _write(repo, "server/app.py", "from server.routers import _validators\n")

    assert _private_import_hits(repo) == []


def test_public_name_under_private_alias_and_external_or_dunder_imports_are_allowed(repo: Path) -> None:
    _write(repo, "lib/retry.py", "def should_retry(exc): ...\n__version__ = '1'\n")
    _write(repo, "lib/i18n.py", "def _(text): ...\n")
    _write(
        repo,
        "lib/backend.py",
        "from lib.retry import should_retry as _should_retry, __version__\n"
        "from lib.i18n import _\nfrom claude_agent_sdk import _internal\n",
    )
    _write(repo, "tests/unit/test_retry.py", "from lib.retry import _private\n")

    assert _private_import_hits(repo) == []


def _hard_delete_hits(root: Path) -> list[tuple[str, int]]:
    return sorted((v.path.as_posix(), v.line) for v in audit(root) if v.rule == "HARD-DELETE")


def test_untagged_delete_calls_and_callbacks_are_reported(repo: Path) -> None:
    _write(
        repo,
        "lib/cleanup.py",
        """import os, shutil, asyncio
from shutil import rmtree
def run(p, items):
    p.unlink(missing_ok=True)
    os.remove(p)
    shutil.rmtree(
        p,
    )
    rmtree(p)
    p.rmdir()
    asyncio.to_thread(p.unlink)
    items.remove(p)
    p.unlink()  # hard-delete: temp -- 本函数刚写下的暂存文件
""",
    )
    _write(repo, "server/drop.py", "import aiofiles.os\nasync def f(p):\n    await aiofiles.os.remove(p)\n")
    _write(repo, "tests/unit/test_cleanup.py", "def test(p):\n    p.unlink()\n")

    assert _hard_delete_hits(repo) == [
        ("lib/cleanup.py", 4),
        ("lib/cleanup.py", 5),
        ("lib/cleanup.py", 6),
        ("lib/cleanup.py", 9),
        ("lib/cleanup.py", 10),
        ("lib/cleanup.py", 11),
        ("server/drop.py", 3),
    ]


def test_delete_functions_and_modules_bound_by_import_aliases_are_reported(repo: Path) -> None:
    _write(
        repo,
        "lib/cleanup.py",
        """from os import remove
from shutil import rmtree as delete_tree
import os as filesystem
import aiofiles.os as aos
async def run(p, items, handler):
    remove(p)
    delete_tree(p)
    filesystem.remove(p)
    await aos.remove(p)
    items.remove(p)
    remove = handler
""",
    )

    assert _hard_delete_hits(repo) == [
        ("lib/cleanup.py", 6),
        ("lib/cleanup.py", 7),
        ("lib/cleanup.py", 8),
        ("lib/cleanup.py", 9),
    ]


def test_hard_delete_tag_needs_known_category_and_reason(repo: Path) -> None:
    _write(
        repo,
        "lib/cleanup.py",
        """def run(p):
    p.unlink()  # hard-delete: temp
    p.unlink()  # hard-delete: temp --
    p.unlink()  # hard-delete: trash -- 理由
    p.unlink()  # hard-delete: temp -- 本流程创建的暂存文件
    p.unlink(
        missing_ok=True,
    )  # hard-delete: rollback -- 撤销写到一半的文件
""",
    )

    assert _hard_delete_hits(repo) == [("lib/cleanup.py", 2), ("lib/cleanup.py", 3), ("lib/cleanup.py", 4)]


def test_pending_trash_category_is_rejected_with_trash_guidance(repo: Path) -> None:
    _write(
        repo,
        "lib/cleanup.py",
        "def run(p):\n    p.unlink()  # hard-delete: pending-trash -- 删一集的媒体应进回收站\n",
    )

    violations = [v for v in audit(repo) if v.rule == "HARD-DELETE"]

    assert [(v.path.as_posix(), v.line) for v in violations] == [("lib/cleanup.py", 2)]
    assert "回收站" in violations[0].guidance
    assert "已退役" in violations[0].guidance


def test_hard_delete_tag_without_delete_call_is_reported(repo: Path) -> None:
    _write(repo, "lib/cleanup.py", "def run(p):\n    trash(p)  # hard-delete: temp -- 已接入回收站\n")

    assert _hard_delete_hits(repo) == [("lib/cleanup.py", 2)]


def test_hard_delete_tag_may_sit_on_any_line_of_the_statement_or_alone_on_the_line_above(repo: Path) -> None:
    _write(
        repo,
        "lib/cleanup.py",
        """async def run(p, q):
    await to_thread(
        p.unlink, missing_ok=True
    )  # hard-delete: temp -- 格式化器拆行后标注落在语句末行
    # hard-delete: temp -- 理由太长时独占上一行
    q.unlink()
    p.unlink()  # hard-delete: temp -- 上一行的行尾标注不覆盖下一行
    q.unlink()
    # hard-delete: temp -- 隔了一行的独占标注不算数

    q.unlink()
""",
    )

    assert _hard_delete_hits(repo) == [("lib/cleanup.py", 8), ("lib/cleanup.py", 9), ("lib/cleanup.py", 11)]


def _patched_name_hits(root: Path) -> list[tuple[str, int]]:
    return [(v.path.as_posix(), v.line) for v in audit(root) if v.rule == "TEST-PATCHED-NAME"]


def test_binding_a_root_fixture_patched_function_at_import_time_is_reported(repo: Path) -> None:
    _write(
        repo,
        "tests/unit/test_by_name.py",
        "from lib.catalog.query import factory_snapshot\n"
        "from lib.catalog.lifecycle import utc_today as today\n"
        "from lib.catalog.query import *\n",
    )
    _write(
        repo,
        "tests/unit/test_by_module.py",
        "import lib.catalog.query\n"
        "import lib.catalog.lifecycle as lc\n"
        "from lib.catalog import query as q\n"
        "SNAPSHOT = lib.catalog.query.factory_snapshot\n"
        "TODAY = lc.utc_today\n"
        "class TestX:\n"
        "    load = q.factory_snapshot\n"
        "def test_default(today=lc.utc_today):\n"
        "    ...\n",
    )
    _write(
        repo,
        "tests/unit/test_by_parent.py",
        "import lib.catalog as catalog\n"
        "from lib import catalog as cat\n"
        "import lib\n"
        "A = catalog.query.factory_snapshot\n"
        "B = cat.lifecycle.utc_today\n"
        "C = lib.catalog.query.factory_snapshot\n",
    )
    _write(
        repo,
        "tests/unit/test_shadowed.py",
        "from lib.catalog import query as catalog\n"
        "LOAD = catalog.factory_snapshot\n"
        "def test_dates():\n"
        "    from lib.catalog import lifecycle as catalog\n"
        "    assert catalog.utc_today()\n",
    )

    assert _patched_name_hits(repo) == [
        ("tests/unit/test_by_module.py", 4),
        ("tests/unit/test_by_module.py", 5),
        ("tests/unit/test_by_module.py", 7),
        ("tests/unit/test_by_module.py", 8),
        ("tests/unit/test_by_name.py", 1),
        ("tests/unit/test_by_name.py", 2),
        ("tests/unit/test_by_name.py", 3),
        ("tests/unit/test_by_parent.py", 4),
        ("tests/unit/test_by_parent.py", 5),
        ("tests/unit/test_by_parent.py", 6),
        ("tests/unit/test_shadowed.py", 2),
    ]


def test_reading_patched_functions_inside_test_bodies_is_allowed(repo: Path) -> None:
    _write(
        repo,
        "tests/unit/test_inside.py",
        "from lib.catalog import lifecycle, query\n"
        "from lib.catalog.query import install_synced_data\n"
        "def test_a():\n"
        "    from lib.catalog.query import factory_snapshot\n"
        "    assert lifecycle.utc_today() and query.factory_snapshot() and factory_snapshot()\n"
        "LATER = lambda: query.factory_snapshot()\n",
    )
    _write(
        repo,
        "tests/integration/lib/catalog/test_factory_snapshot.py",
        "from lib.catalog.query import factory_snapshot\n",
    )
    _write(repo, "lib/catalog/reader.py", "from lib.catalog.query import factory_snapshot\n")

    assert _patched_name_hits(repo) == []


def test_media_backend_retry_decorator_and_substring_import_are_reported(repo: Path) -> None:
    _write(
        repo,
        "lib/backends/image_backends/bad_retry.py",
        "from lib.infra.retry import should_retry, with_retry_async\n"
        "@with_retry_async()\n"
        "async def generate():\n"
        "    return should_retry(RuntimeError('500'), ())\n",
    )
    _write(
        repo,
        "lib/backends/video_backends/aliased_retry.py",
        "import lib.infra.retry as r\n"
        "@r.with_retry_async()\n"
        "async def submit():\n"
        "    return r.should_retry(RuntimeError('500'), ())\n",
    )
    _write(
        repo,
        "lib/backends/audio_backends/dotted_retry.py",
        "import lib.infra.retry\n"
        "from lib.infra import retry as retry_mod\n"
        "def check(exc):\n"
        "    a = lib.infra.retry.should_retry(exc, ())\n"
        "    b = retry_mod.should_retry\n"
        "    return a, b\n",
    )
    _write(
        repo,
        "lib/backends/backend_runtime.py",
        "from lib.infra.retry import with_retry_async\n@with_retry_async()\nasync def _persist():\n    pass\n",
    )

    hits = [(v.path.as_posix(), v.line) for v in audit(repo) if v.rule == "MEDIA-BACKEND-RETRY-DECORATOR"]
    assert hits == [
        ("lib/backends/audio_backends/dotted_retry.py", 4),
        ("lib/backends/audio_backends/dotted_retry.py", 5),
        ("lib/backends/image_backends/bad_retry.py", 1),
        ("lib/backends/image_backends/bad_retry.py", 2),
        ("lib/backends/video_backends/aliased_retry.py", 2),
        ("lib/backends/video_backends/aliased_retry.py", 4),
    ]


def test_direct_sdk_client_instantiation_in_media_backends_is_reported(repo: Path) -> None:
    _write(
        repo,
        "lib/backends/image_backends/direct_sdk.py",
        "from openai import AsyncOpenAI\n"
        "from google import genai as _genai\n"
        "import xai_sdk\n"
        "def make():\n"
        "    a = AsyncOpenAI(api_key='k')\n"
        "    b = _genai.Client(api_key='k')\n"
        "    c = xai_sdk.AsyncClient(api_key='k')\n"
        "    return a, b, c\n",
    )
    _write(
        repo,
        "lib/backends/audio_backends/partial_sdk.py",
        "from functools import partial\nfrom google.genai import Client\nfactory = partial(Client, api_key='k')\n",
    )
    _write(
        repo,
        "lib/backends/openai_shared.py",
        "from openai import AsyncOpenAI\n"
        "def create_openai_client():\n"
        "    return AsyncOpenAI(api_key='k', max_retries=0)\n",
    )
    _write(
        repo,
        "lib/custom_provider/discovery.py",
        "from openai import OpenAI\ndef discover():\n    return OpenAI(api_key='k')\n",
    )

    hits = [(v.path.as_posix(), v.line) for v in audit(repo) if v.rule == "SDK-CLIENT-FACTORY"]
    assert hits == [
        ("lib/backends/audio_backends/partial_sdk.py", 3),
        ("lib/backends/image_backends/direct_sdk.py", 5),
        ("lib/backends/image_backends/direct_sdk.py", 6),
        ("lib/backends/image_backends/direct_sdk.py", 7),
    ]


def test_sdk_import_alias_is_local_to_each_function(repo: Path) -> None:
    _write(
        repo,
        "lib/backends/video_backends/example.py",
        "def direct():\n    from openai import AsyncOpenAI as client\n    return client()\n"
        "def shared():\n    from lib.backends.openai_shared import create_openai_client as client\n    return client()\n",
    )
    assert [v.line for v in audit(repo) if v.rule == "SDK-CLIENT-FACTORY"] == [3]


def test_relative_retry_alias_in_decorator(repo: Path) -> None:
    _write(
        repo,
        "lib/backends/video_backends/example.py",
        "from ...infra.retry import with_retry_async as retry_call\n@retry_call()\nasync def generate(): pass\n",
    )
    assert [v.line for v in audit(repo) if v.rule == "MEDIA-BACKEND-RETRY-DECORATOR"] == [1, 2]


def test_baseline_ratchet_blocks_growth_and_allows_shrink(repo: Path, monkeypatch) -> None:
    import subprocess

    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)

    def _git(*args: str) -> None:
        subprocess.run(
            ("git", *args),
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
        )

    _git("init", "-b", "main")
    _git("config", "user.email", "test@example.com")
    _git("config", "user.name", "Test")
    _write(
        repo,
        "scripts/audit_tests_baseline.json",
        json.dumps({"entries": {"PRIVATE-PATCH tests/unit/a.py::svc._x": 2}}),
    )
    _write(
        repo,
        "frontend/.dependency-cruiser-known-violations.json",
        json.dumps([{"rule": {"name": "no-circular"}, "from": "src/a.ts", "to": "src/b.ts"}]),
    )
    _git("add", ".")
    _git("commit", "--no-gpg-sign", "-m", "base")
    _git("checkout", "-b", "feature")

    # 缩小或删减基线放行
    _write(
        repo,
        "scripts/audit_tests_baseline.json",
        json.dumps({"entries": {"PRIVATE-PATCH tests/unit/a.py::svc._x": 1}}),
    )
    _write(repo, "frontend/.dependency-cruiser-known-violations.json", json.dumps([]))
    assert [v for v in audit(repo) if v.rule == "BASELINE-GROWTH"] == []

    # 调大计数或新增条目（Python 与前端双基线）一律阻断
    _write(
        repo,
        "scripts/audit_tests_baseline.json",
        json.dumps(
            {
                "entries": {
                    "PRIVATE-PATCH tests/unit/a.py::svc._x": 3,
                    "INTEG-CORE-MOCK tests/integration/b.py::MagicMock(ConfigService)": 1,
                }
            }
        ),
    )
    _write(
        repo,
        "frontend/.dependency-cruiser-known-violations.json",
        json.dumps(
            [
                {"rule": {"name": "no-circular"}, "from": "src/a.ts", "to": "src/b.ts"},
                {"rule": {"name": "utils-no-upward-imports"}, "from": "src/utils/u.ts", "to": "src/components/C.tsx"},
            ]
        ),
    )
    growth = [v for v in audit(repo) if v.rule == "BASELINE-GROWTH"]
    assert [(v.path.as_posix(), v.rule) for v in growth] == [
        ("scripts/audit_tests_baseline.json", "BASELINE-GROWTH"),
        ("scripts/audit_tests_baseline.json", "BASELINE-GROWTH"),
        ("frontend/.dependency-cruiser-known-violations.json", "BASELINE-GROWTH"),
    ]
