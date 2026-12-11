"""`scripts/audit_tests.py` 的契约测试：覆盖全部保留规则、实例级私有 patch、集成核心协作者红线与只减不增基线。"""

import json
import textwrap
from pathlib import Path

from scripts import audit_tests


def _write(root: Path, rel: str, content: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(content).lstrip("\n"), encoding="utf-8")
    return path


def _rules(root: Path, *, baseline_path: Path | None = None) -> list[tuple[str, str]]:
    tests_dir = root / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    frontend_src = root / "frontend" / "src"
    violations = audit_tests.audit(
        root,
        [tests_dir],
        frontend_src if frontend_src.is_dir() else None,
        baseline_path=baseline_path,
    )
    return [(v.rule, v.path) for v in violations]


def test_parse_fail_reports_syntax_error(tmp_path: Path) -> None:
    _write(tmp_path, "tests/unit/test_broken.py", "def test_bad(:\n    pass\n")
    assert _rules(tmp_path) == [("PARSE-FAIL", "tests/unit/test_broken.py")]


def test_conftest_import_and_fixture_shadowing(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "tests/conftest.py",
        """
        import pytest

        @pytest.fixture
        def shared_env():
            return 1
        """,
    )
    _write(
        tmp_path,
        "tests/unit/conftest.py",
        """
        import pytest
        from tests.conftest import shared_env

        @pytest.fixture(name="shared_env")
        def _shadow_env():
            return 2
        """,
    )
    _write(
        tmp_path,
        "tests/unit/test_override.py",
        """
        import pytest

        @pytest.fixture
        def shared_env():
            return 3
        """,
    )
    assert _rules(tmp_path) == [
        ("CONFTEST-IMPORT", "tests/unit/conftest.py"),
        ("CONFTEST-SHADOW", "tests/unit/conftest.py"),
        ("FIXTURE-OVERRIDE", "tests/unit/test_override.py"),
    ]


def test_class_scoped_fixture_does_not_trigger_override(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "tests/conftest.py",
        """
        import pytest

        @pytest.fixture
        def client():
            return object()
        """,
    )
    _write(
        tmp_path,
        "tests/unit/test_scoped.py",
        """
        import pytest

        class TestLocal:
            @pytest.fixture
            def client(self):
                return object()
        """,
    )
    assert _rules(tmp_path) == []


def test_name_split_and_fe_tests_dir(tmp_path: Path) -> None:
    _write(tmp_path, "tests/unit/test_billing_more.py", "def test_ok():\n    assert True\n")
    _write(tmp_path, "tests/unit/test_usage_extraction.py", "def test_ok():\n    assert True\n")
    _write(tmp_path, "frontend/src/components/__tests__/Panel.test.tsx", "export {};\n")
    _write(tmp_path, "frontend/src/components/Panel.drama_extra.test.tsx", "export {};\n")
    _write(tmp_path, "frontend/src/components/Panel.drama.test.tsx", "export {};\n")

    assert _rules(tmp_path) == [
        ("FE-TESTS-DIR", "frontend/src/components/__tests__/Panel.test.tsx"),
        ("NAME-SPLIT", "frontend/src/components/Panel.drama_extra.test.tsx"),
        ("NAME-SPLIT", "tests/unit/test_billing_more.py"),
    ]


def test_private_patch_detects_module_and_instance_level_and_allows_dunder(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "tests/unit/test_private.py",
        """
        from unittest.mock import patch
        from unittest.mock import patch as replace

        def test_other_scope():
            from dataclasses import replace

            return replace

        def test_cases(monkeypatch, service):
            monkeypatch.setattr(service, "_internal_save", lambda: None)
            with patch.object(service, "_hidden_helper", return_value=1):
                pass
            with replace.object(service, "_aliased_private", return_value=1):
                pass
            with patch("lib.billing.ledger._compute_raw"):
                pass
            with monkeypatch.context() as mp:
                mp.setattr(service, "_via_context", 1)
            # dunder 与公开属性允许
            monkeypatch.setattr(service, "__repr__", lambda self: "ok")
            monkeypatch.setattr(service, "public_hook", lambda: None)
        """,
    )
    violations = audit_tests.audit(tmp_path, [tmp_path / "tests"])
    assert [(v.rule, v.target) for v in violations] == [
        ("PRIVATE-PATCH", "service._internal_save"),
        ("PRIVATE-PATCH", "service._hidden_helper"),
        ("PRIVATE-PATCH", "service._aliased_private"),
        ("PRIVATE-PATCH", "lib.billing.ledger._compute_raw"),
        ("PRIVATE-PATCH", "service._via_context"),
    ]


def test_integration_core_collaborator_mock_rejected(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "tests/integration/test_core_mock.py",
        """
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock, patch
        from lib.artifacts.artifact_manifest import ArtifactManifest
        from lib.config.service import ConfigService
        from lib.generation.generation_queue import GenerationQueue
        from lib.project.project_manager import ProjectManager
        from tests.fakes import use_generation_queue, use_project_manager

        def test_bad_mocks(monkeypatch, tmp_path, typed_pm: ProjectManager):
            monkeypatch.setattr(ArtifactManifest, "register_descriptor", lambda *a, **kw: None)
            pm = ProjectManager(tmp_path)
            queue = GenerationQueue(session_factory=None)
            monkeypatch.setattr(pm, "load_project", lambda name: {})
            monkeypatch.setattr(typed_pm, "load_project", lambda name: {})
            svc = MagicMock(spec=ConfigService)
            _ = svc
            replacement = MagicMock()
            fake_queue = AsyncMock()
            with patch("server.routers.projects.projects.get_project_manager", return_value=MagicMock()):
                pass
            with patch("server.routers.projects.projects.get_project_manager", return_value={}):
                pass
            with patch("server.routers.projects.projects.get_project_manager", return_value=replacement):
                pass
            # 核心单例入口传入 mock / 非可证真实实例禁止；可静态证明的真实实例放行
            monkeypatch.setattr("server.routers.projects.projects.get_project_manager", lambda: replacement)
            monkeypatch.setattr("server.routers.generation.generate.get_generation_queue", lambda: fake_queue)
            monkeypatch.setattr("server.routers.projects.projects.get_project_manager", lambda: pm)
            monkeypatch.setattr("server.routers.generation.generate.get_generation_queue", lambda: queue)
            # 向 scope 绑定器传入 Mock / SimpleNamespace 禁止
            use_project_manager(monkeypatch, MagicMock())
            use_project_manager(monkeypatch, replacement)
            use_project_manager(monkeypatch, SimpleNamespace())
            use_generation_queue(monkeypatch, fake_queue)
            # 真实实例走 scope 绑定器允许
            use_project_manager(monkeypatch, pm)
            use_project_manager(monkeypatch, typed_pm)
            use_generation_queue(monkeypatch, queue)
        """,
    )
    violations = audit_tests.audit(tmp_path, [tmp_path / "tests"])
    assert [(v.rule, v.target) for v in violations] == [
        ("INTEG-CORE-MOCK", "lib.artifacts.artifact_manifest.ArtifactManifest.register_descriptor"),
        ("INTEG-CORE-MOCK", "ProjectManager.load_project"),
        ("INTEG-CORE-MOCK", "ProjectManager.load_project"),
        ("INTEG-CORE-MOCK", "MagicMock(ConfigService)"),
        ("INTEG-CORE-MOCK", "server.routers.projects.projects.get_project_manager"),
        ("INTEG-CORE-MOCK", "server.routers.projects.projects.get_project_manager"),
        ("INTEG-CORE-MOCK", "server.routers.projects.projects.get_project_manager"),
        ("INTEG-CORE-MOCK", "server.routers.projects.projects.get_project_manager"),
        ("INTEG-CORE-MOCK", "server.routers.generation.generate.get_generation_queue"),
        ("INTEG-CORE-MOCK", "use_project_manager(MagicMock)"),
        ("INTEG-CORE-MOCK", "use_project_manager(replacement)"),
        ("INTEG-CORE-MOCK", "use_project_manager(SimpleNamespace)"),
        ("INTEG-CORE-MOCK", "use_generation_queue(fake_queue)"),
    ]
    # 缩小扫描目录到 tests/integration 仍应执行集成测试红线，且重叠目录去重不重复计数
    narrow = audit_tests.audit(tmp_path, [tmp_path / "tests" / "integration", tmp_path / "tests"])
    assert len(narrow) == len(violations)


def test_integration_binder_signatures_consumer_alias_and_assignment_order(tmp_path: Path) -> None:
    """覆盖实际 binder 签名、同文件 helper 透传、消费方别名 getter 打桩与重赋值为真实实例的阴性对照。"""
    _write(
        tmp_path,
        "server/routers/demo_consumer.py",
        """
        from lib.project.project_manager import get_project_manager as load_pm
        from lib.generation.generation_queue import get_generation_queue as load_queue
        """,
    )
    _write(
        tmp_path,
        "tests/integration/test_binder_guards.py",
        """
        from unittest.mock import MagicMock
        from lib.generation.generation_queue import GenerationQueue
        from lib.project.project_manager import ProjectManager, bind_project_manager
        from server.routers import demo_consumer
        from tests.fakes import use_generation_queue, use_project_manager

        class _FakePM:
            pass

        class _FakeQueue:
            pass

        def _client(monkeypatch, pm, queue):
            use_project_manager(monkeypatch, pm)
            use_generation_queue(monkeypatch, queue)

        def test_cases(monkeypatch, tmp_path):
            # 1. bind_project_manager 关键字参数与位置参数传入 mock / 自定义 Fake
            with bind_project_manager(target=MagicMock()):
                pass
            use_project_manager(monkeypatch, _FakePM())
            # 2. 通过同文件 helper 透传自定义 Fake 替身
            fake_pm = _FakePM()
            fake_q = _FakeQueue()
            _client(monkeypatch, fake_pm, fake_q)
            # 3. 消费方重命名导入的核心单例 getter 传入非可证真实实例时仍应被拦截
            monkeypatch.setattr(demo_consumer, "load_pm", lambda: _FakePM())
            monkeypatch.setattr("server.routers.demo_consumer.load_queue", lambda: _FakeQueue())
            # 4. 阴性对照：变量先赋 MagicMock 后改赋真实 ProjectManager 再传入 binder，不应误报
            reassigned = MagicMock()
            reassigned = ProjectManager(tmp_path)
            use_project_manager(monkeypatch, reassigned)
            # 5. 阴性对照：通过同文件 helper 传入真实实例，不应误报
            real_pm = ProjectManager(tmp_path)
            real_q = GenerationQueue()
            _client(monkeypatch, real_pm, real_q)
            # 6. 阴性对照：直接构造或可静态证明的真实实例注入核心单例 getter 放行
            monkeypatch.setattr(demo_consumer, "load_pm", lambda: real_pm)
            monkeypatch.setattr("server.routers.demo_consumer.load_queue", lambda: GenerationQueue())
        """,
    )
    violations = audit_tests.audit(tmp_path, [tmp_path / "tests"])
    assert [(v.rule, v.target) for v in violations] == [
        ("INTEG-CORE-MOCK", "bind_project_manager(MagicMock)"),
        ("INTEG-CORE-MOCK", "use_project_manager(_FakePM)"),
        ("INTEG-CORE-MOCK", "use_project_manager(fake_pm)"),
        ("INTEG-CORE-MOCK", "use_generation_queue(fake_q)"),
        ("INTEG-CORE-MOCK", "server.routers.demo_consumer.load_pm"),
        ("INTEG-CORE-MOCK", "server.routers.demo_consumer.load_queue"),
    ]


def test_integration_getter_provably_real_allowlist_and_private_imports(tmp_path: Path) -> None:
    """核心单例 getter 仅放行可静态证明的真实实例；tests/integration/ 零基线禁止生产私有符号导入。"""
    _write(
        tmp_path,
        "tests/integration/test_guardrail_lock.py",
        """
        from unittest.mock import MagicMock
        from lib.generation.generation_queue import GenerationQueue
        from lib.i18n import _
        from lib.project.project_manager import ProjectManager
        from lib.project.project_store import _load_raw_project
        from server.routers.demo import _internal_helper as helper_alias
        import server.routers.demo as demo

        def _make_unknown():
            return object()

        def test_getter_allowlist_and_instance_mock(monkeypatch, tmp_path):
            # 1. 类型注解 + 未知调用赋值：仍拦实例方法 mock，但不得作为 getter 真实实例白名单放行
            annotated_unknown: ProjectManager = _make_unknown()
            monkeypatch.setattr(annotated_unknown, "load_project", lambda name: {})
            monkeypatch.setattr(demo, "get_project_manager", lambda: annotated_unknown)
            # 2. MagicMock(spec=ProjectManager) 与错误核心类不得放行
            monkeypatch.setattr(demo, "get_project_manager", lambda: MagicMock(spec=ProjectManager))
            monkeypatch.setattr(demo, "get_project_manager", lambda: GenerationQueue())
            # 3. 拆包重赋清零先前真实类型
            pm = ProjectManager(tmp_path)
            pm, _other = (_make_unknown(), None)
            monkeypatch.setattr(demo, "get_project_manager", lambda: pm)
            # 4. 阴性对照：可证真实实例通过
            real_pm = ProjectManager(tmp_path)
            monkeypatch.setattr(demo, "get_project_manager", lambda: real_pm)
            monkeypatch.setattr(demo, "get_generation_queue", lambda: GenerationQueue())
            _ = _
            _ = (_load_raw_project, helper_alias)
        """,
    )
    _write(
        tmp_path,
        "tests/unit/test_unit_private_import_allowed.py",
        """
        from lib.project.project_store import _load_raw_project

        def test_ok():
            assert _load_raw_project is not None
        """,
    )
    violations = audit_tests.audit(tmp_path, [tmp_path / "tests"])
    assert [(v.rule, v.target) for v in violations] == [
        ("INTEG-CORE-MOCK", "ProjectManager.load_project"),
        ("INTEG-CORE-MOCK", "server.routers.demo.get_project_manager"),
        ("INTEG-CORE-MOCK", "server.routers.demo.get_project_manager"),
        ("INTEG-CORE-MOCK", "MagicMock(ProjectManager)"),
        ("INTEG-CORE-MOCK", "server.routers.demo.get_project_manager"),
        ("INTEG-CORE-MOCK", "server.routers.demo.get_project_manager"),
        ("INTEG-PRIVATE-IMPORT", "lib.project.project_store._load_raw_project"),
        ("INTEG-PRIVATE-IMPORT", "server.routers.demo._internal_helper"),
    ]


def test_integration_lexical_scope_isolation_alias_forwarding_and_helper_override(tmp_path: Path) -> None:
    """词法作用域隔离赋值历史、变量转交保留 mock 状态、helper 重写参数不误报透传。"""
    _write(
        tmp_path,
        "tests/integration/test_scope_and_alias.py",
        """
        from unittest.mock import MagicMock
        from lib.project.project_manager import ProjectManager
        from tests.fakes import use_project_manager

        def _overwriting_helper(monkeypatch, pm, tmp_path):
            pm = ProjectManager(tmp_path)
            use_project_manager(monkeypatch, pm)

        def test_outer_real_inner_mock_isolated(monkeypatch, tmp_path):
            pm = ProjectManager(tmp_path)

            def _unused_inner():
                pm = MagicMock()
                return pm

            use_project_manager(monkeypatch, pm)

        def test_outer_real_inner_mock_flagged_inside_inner(monkeypatch, tmp_path):
            pm = ProjectManager(tmp_path)

            def _inner_uses_mock():
                pm = MagicMock()
                use_project_manager(monkeypatch, pm)

            _inner_uses_mock()

        def test_outer_mock_inner_real_still_flags_outer(monkeypatch, tmp_path):
            pm = MagicMock()

            def _unused_real_inner():
                pm = ProjectManager(tmp_path)
                return pm

            use_project_manager(monkeypatch, pm)

        def test_variable_alias_forwarding_and_reset(monkeypatch, tmp_path):
            replacement = MagicMock()
            copied = replacement
            use_project_manager(monkeypatch, copied)
            copied = ProjectManager(tmp_path)
            use_project_manager(monkeypatch, copied)
            _overwriting_helper(monkeypatch, MagicMock(), tmp_path)
        """,
    )
    violations = audit_tests.audit(tmp_path, [tmp_path / "tests"])
    assert [(v.rule, v.target, v.line) for v in violations] == [
        ("INTEG-CORE-MOCK", "use_project_manager(pm)", 23),
        ("INTEG-CORE-MOCK", "use_project_manager(pm)", 34),
        ("INTEG-CORE-MOCK", "use_project_manager(copied)", 39),
    ]


def test_integration_storage_io_fault_injection_exempted_and_bypass_rejected(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "tests/integration/test_io_fault.py",
        """
        from pathlib import Path
        from unittest.mock import patch
        from lib.artifacts.artifact_manifest import ArtifactManifest
        from lib.project.project_manager import ProjectManager

        def _boom(*a, **kw):
            raise OSError("disk full")

        def test_io_boundaries(monkeypatch, tmp_path):
            # 存储/外部 IO 边界天然放行
            monkeypatch.setattr(Path, "unlink", lambda self: (_ for _ in ()).throw(OSError("busy")))
            monkeypatch.setattr("lib.material.storage.upload_bytes", lambda *a, **kw: (_ for _ in ()).throw(OSError()))
            # 带理由的真实故障注入豁免
            monkeypatch.setattr(
                ArtifactManifest,
                "register_descriptor",
                lambda *a, **kw: (_ for _ in ()).throw(OSError("disk full")),
            )  # audit-tests: io-fault-injection -- 模拟磁盘满时的原子回滚
            monkeypatch.setattr(
                ArtifactManifest,
                "register_descriptor",
                _boom,
            )  # audit-tests: io-fault-injection -- 模拟写盘失败
            # 不带理由的裸豁免注释不放行
            monkeypatch.setattr(
                ArtifactManifest,
                "register_descriptor",
                _boom,
            )  # audit-tests: io-fault-injection
            # 字符串字面量伪造注释标记不放行
            pm = ProjectManager(tmp_path)
            monkeypatch.setattr(pm, "load_project", lambda name: "# audit-tests: io-fault-injection -- fake")
            # 用真实注释掩盖非故障成功替身或无异常 side_effect 序列也不放行
            with patch.object(
                ArtifactManifest,
                "register_descriptor",
                return_value={"ok": True},
            ):  # audit-tests: io-fault-injection -- 假装故障
                pass
            with patch.object(
                ArtifactManifest,
                "register_descriptor",
                side_effect=[None],
            ):  # audit-tests: io-fault-injection -- 假装故障序列
                pass
            # 纯内存业务逻辑方法不允许以 IO 故障豁免（含带 create 等词缀的方法）
            with patch.object(
                ProjectManager,
                "normalize_project_name",
                side_effect=ValueError("bad"),
            ):  # audit-tests: io-fault-injection -- 非 IO 方法
                pass
            with patch.object(
                ProjectManager,
                "create_generated_assets",
                side_effect=ValueError("bad"),
            ):  # audit-tests: io-fault-injection -- 非 IO 业务方法
                pass
        """,
    )
    violations = audit_tests.audit(tmp_path, [tmp_path / "tests"])
    assert [(v.rule, v.target) for v in violations] == [
        ("INTEG-CORE-MOCK", "lib.artifacts.artifact_manifest.ArtifactManifest.register_descriptor"),
        ("INTEG-CORE-MOCK", "ProjectManager.load_project"),
        ("INTEG-CORE-MOCK", "lib.artifacts.artifact_manifest.ArtifactManifest.register_descriptor"),
        ("INTEG-CORE-MOCK", "lib.artifacts.artifact_manifest.ArtifactManifest.register_descriptor"),
        ("INTEG-CORE-MOCK", "lib.project.project_manager.ProjectManager.normalize_project_name"),
        ("INTEG-CORE-MOCK", "lib.project.project_manager.ProjectManager.create_generated_assets"),
    ]


def test_baseline_ratchet_allows_frozen_blocks_new_and_flags_stale(tmp_path: Path) -> None:
    test_file = _write(
        tmp_path,
        "tests/unit/test_legacy.py",
        """
        def test_legacy(monkeypatch, svc):
            monkeypatch.setattr(svc, "_old_hook", lambda: None)
        """,
    )
    baseline_file = tmp_path / "baseline.json"
    baseline_file.write_text(
        json.dumps({"entries": {"PRIVATE-PATCH tests/unit/test_legacy.py::svc._old_hook": 1}}),
        encoding="utf-8",
    )

    # 精确匹配基线：通过
    assert _rules(tmp_path, baseline_path=baseline_file) == []

    # 新增同类违规（计数增长）：阻断
    test_file.write_text(
        "def test_legacy(monkeypatch, svc):\n"
        "    monkeypatch.setattr(svc, '_old_hook', lambda: None)\n"
        "    monkeypatch.setattr(svc, '_old_hook', lambda: None)\n",
        encoding="utf-8",
    )
    assert _rules(tmp_path, baseline_path=baseline_file) == [("PRIVATE-PATCH", "tests/unit/test_legacy.py")]

    # 修复存量但未更新基线：触发 BASELINE-STALE，且指向实际读取的基线文件路径
    test_file.write_text("def test_legacy():\n    assert True\n", encoding="utf-8")
    assert _rules(tmp_path, baseline_path=baseline_file) == [("BASELINE-STALE", "baseline.json")]
    default_baseline = tmp_path / audit_tests.DEFAULT_BASELINE_FILE
    default_baseline.parent.mkdir(parents=True, exist_ok=True)
    default_baseline.write_text(baseline_file.read_text(encoding="utf-8"), encoding="utf-8")
    assert _rules(tmp_path, baseline_path=default_baseline) == [("BASELINE-STALE", audit_tests.DEFAULT_BASELINE_FILE)]


def test_integration_cfg_walrus_lambda_class_helpers_sameline_and_nested_imports(tmp_path: Path) -> None:
    """覆盖控制流分支保守合流、海象赋值、lambda 默认值与晚绑定闭包、类/静态方法 helper、同行多语句与嵌套 import 隔离。"""
    _write(
        tmp_path,
        "tests/integration/test_cfg_and_edges.py",
        """
        from unittest.mock import MagicMock
        from unittest.mock import patch as replace
        from lib.project.project_manager import ProjectManager
        from tests.fakes import use_project_manager

        TARGET = "server.routers.projects.projects.get_project_manager"

        def test_conditional_branch_cannot_prove_real(monkeypatch, tmp_path):
            pm = MagicMock()
            if False:
                pm = ProjectManager(tmp_path)
            use_project_manager(monkeypatch, pm)
            monkeypatch.setattr("server.routers.projects.projects.get_project_manager", lambda: pm)

        def test_walrus_updates_state_and_direct_binder_arg(monkeypatch, tmp_path):
            pm = ProjectManager(tmp_path)
            (pm := MagicMock())
            monkeypatch.setattr("server.routers.projects.projects.get_project_manager", lambda: pm)
            use_project_manager(monkeypatch, (bound := MagicMock()))
            use_project_manager(monkeypatch, bound)

        def test_lambda_default_and_late_closure_reassignment(monkeypatch, tmp_path):
            pm = ProjectManager(tmp_path)
            monkeypatch.setattr("server.routers.projects.projects.get_project_manager", lambda pm=MagicMock(): pm)
            monkeypatch.setattr("server.routers.projects.projects.get_project_manager", lambda: pm)
            pm = MagicMock()

        def test_parameterized_lambda_default_timing_and_constructor_shadow(monkeypatch, tmp_path):
            pm = MagicMock()
            monkeypatch.setattr(
                "server.routers.projects.projects.get_project_manager",
                lambda pm=pm, later=(pm := ProjectManager(tmp_path)): pm,
            )
            monkeypatch.setattr(
                "server.routers.projects.projects.get_project_manager",
                lambda ProjectManager=MagicMock: ProjectManager(),
            )

        def test_lambda_body_retains_closure_and_local_patch_aliases(monkeypatch):
            from unittest.mock import patch as local_patch

            pm = MagicMock()
            bind = lambda: use_project_manager(monkeypatch, pm)
            bind()
            create_patch = lambda: local_patch("lib.billing.ledger._compute_raw")
            with create_patch():
                pass

        def test_ifexp_boolop_compare_and_comp_preserve_mock_taint(monkeypatch, tmp_path):
            pm1 = MagicMock()
            pm1 = ProjectManager(tmp_path) if False else pm1
            use_project_manager(monkeypatch, pm1)

            pm2 = MagicMock()
            pm2 = pm2 or ProjectManager(tmp_path)
            use_project_manager(monkeypatch, pm2)

            pm3 = MagicMock()
            2 < 1 < (pm3 := ProjectManager(tmp_path))
            use_project_manager(monkeypatch, pm3)

            pm4 = MagicMock()
            _ = [(pm4 := ProjectManager(tmp_path)) for _ in []]
            use_project_manager(monkeypatch, pm4)

        def test_loop_fixed_point_try_intermediate_and_match_guard_fallthrough(monkeypatch, tmp_path):
            a = ProjectManager(tmp_path)
            b = ProjectManager(tmp_path)
            c = ProjectManager(tmp_path)
            for _ in range(3):
                a = b
                b = c
                c = MagicMock()
                use_project_manager(monkeypatch, a)

            pm_try = ProjectManager(tmp_path)
            try:
                pm_try = MagicMock()
                int("invalid")
                pm_try = ProjectManager(tmp_path)
            except ValueError:
                use_project_manager(monkeypatch, pm_try)

            pm_match = ProjectManager(tmp_path)
            match 0:
                case _ if (pm_match := MagicMock()) and False:
                    pass
                case _:
                    use_project_manager(monkeypatch, pm_match)

        class TestHelperMethods:
            def _client(self, monkeypatch, pm):
                use_project_manager(monkeypatch, pm)

            @staticmethod
            def _static_client(monkeypatch, pm):
                use_project_manager(monkeypatch, pm)

            def test_method_helpers(self, monkeypatch, tmp_path):
                self._client(monkeypatch, MagicMock())
                self._static_client(monkeypatch, MagicMock())
                TestHelperMethods._client(self, monkeypatch, MagicMock())
                self._client(monkeypatch, ProjectManager(tmp_path))
                self._static_client(monkeypatch, ProjectManager(tmp_path))
                TestHelperMethods._client(self, monkeypatch, ProjectManager(tmp_path))

        def test_nested_import_does_not_shadow_outer_patch_alias():
            def unused():
                from dataclasses import replace
                return replace

            with replace("server.routers.projects.projects.get_project_manager", return_value=MagicMock()):
                pass

        def test_same_line_statement_order(monkeypatch, tmp_path):
            pm = MagicMock(); use_project_manager(monkeypatch, pm)
            real = ProjectManager(tmp_path); monkeypatch.setattr("server.routers.projects.projects.get_project_manager", lambda: real)
        """,
    )
    violations = audit_tests.audit(tmp_path, [tmp_path / "tests"])
    assert [(v.rule, v.target) for v in violations] == [
        ("INTEG-CORE-MOCK", "use_project_manager(pm)"),
        ("INTEG-CORE-MOCK", "server.routers.projects.projects.get_project_manager"),
        ("INTEG-CORE-MOCK", "server.routers.projects.projects.get_project_manager"),
        ("INTEG-CORE-MOCK", "use_project_manager(MagicMock)"),
        ("INTEG-CORE-MOCK", "use_project_manager(bound)"),
        ("INTEG-CORE-MOCK", "server.routers.projects.projects.get_project_manager"),
        ("INTEG-CORE-MOCK", "server.routers.projects.projects.get_project_manager"),
        ("INTEG-CORE-MOCK", "server.routers.projects.projects.get_project_manager"),
        ("INTEG-CORE-MOCK", "server.routers.projects.projects.get_project_manager"),
        ("INTEG-CORE-MOCK", "use_project_manager(pm)"),
        ("INTEG-CORE-MOCK", "use_project_manager(pm1)"),
        ("INTEG-CORE-MOCK", "use_project_manager(pm2)"),
        ("INTEG-CORE-MOCK", "use_project_manager(pm3)"),
        ("INTEG-CORE-MOCK", "use_project_manager(pm4)"),
        ("INTEG-CORE-MOCK", "use_project_manager(a)"),
        ("INTEG-CORE-MOCK", "use_project_manager(pm_try)"),
        ("INTEG-CORE-MOCK", "use_project_manager(pm_match)"),
        ("INTEG-CORE-MOCK", "use_project_manager(MagicMock)"),
        ("INTEG-CORE-MOCK", "use_project_manager(MagicMock)"),
        ("INTEG-CORE-MOCK", "use_project_manager(MagicMock)"),
        ("INTEG-CORE-MOCK", "server.routers.projects.projects.get_project_manager"),
        ("INTEG-CORE-MOCK", "use_project_manager(pm)"),
        ("PRIVATE-PATCH", "lib.billing.ledger._compute_raw"),
    ]


def test_integration_lattice_convergence_finally_nonlocal_nullable_new_callable_and_nested_patch(
    tmp_path: Path,
) -> None:
    """覆盖循环类型交换收敛、4 层倒序透传包装器、内联/求值序实参、推导式局部绑定、无值注解、finally 异常态、可空参数、new_callable/**kwargs、复合接收者、nonlocal、import 私有模块与嵌套外层 patch 别名。"""
    fixture = _write(
        tmp_path,
        "tests/integration/test_round4_regressions.py",
        """
        import server.routers._validators as priv_validators
        from typing import Optional
        from unittest.mock import MagicMock, patch
        from lib.generation.generation_queue import GenerationQueue
        from lib.project.project_manager import ProjectManager
        from tests.fakes import use_project_manager

        def wrap_a(monkeypatch, pm):
            wrap_b(monkeypatch, pm)

        def wrap_b(monkeypatch, pm):
            wrap_c(monkeypatch, pm)

        def wrap_c(monkeypatch, pm):
            wrap_d(monkeypatch, pm)

        def wrap_d(monkeypatch, pm):
            use_project_manager(monkeypatch, pm)

        def test_loop_core_type_swap_terminates(monkeypatch, tmp_path):
            a = ProjectManager(tmp_path)
            b = GenerationQueue()
            for idx in range(3):
                if idx % 2 == 0:
                    tmp = a
                    a = b
                    b = tmp
                else:
                    a = ProjectManager(tmp_path)
                    b = GenerationQueue()
            monkeypatch.setattr(a, "load_project", lambda name: None)

        def test_four_layer_wrapper_and_inline_and_arg_eval_order(monkeypatch, tmp_path):
            real_pm = ProjectManager(tmp_path)
            wrap_a(monkeypatch, MagicMock())
            wrap_a(monkeypatch, real_pm)
            use_project_manager(monkeypatch, MagicMock() if tmp_path else real_pm)
            pm = MagicMock()
            use_project_manager(pm=pm, monkeypatch=monkeypatch if (pm := real_pm) else monkeypatch)
            # 推导式内部迭代变量遮蔽外层 mock，不误报；结束后外层仍保持 mock 状态
            pm_comp = MagicMock()
            _ = [use_project_manager(monkeypatch, pm_comp) for pm_comp in [real_pm]]
            use_project_manager(monkeypatch, pm_comp)
            # 复合接收者表达式（IfExp）保留核心协作者类型
            left = ProjectManager(tmp_path)
            right = ProjectManager(tmp_path)
            monkeypatch.setattr(left if tmp_path else right, "load_project", lambda name: None)

        def test_valueless_annotation_and_try_finally_exception_state(monkeypatch, tmp_path):
            pm = MagicMock()
            pm: ProjectManager
            use_project_manager(monkeypatch, pm)

            pm_fin = ProjectManager(tmp_path)
            try:
                pm_fin = MagicMock()
                int("invalid")
                pm_fin = ProjectManager(tmp_path)
            finally:
                use_project_manager(monkeypatch, pm_fin)  # FINALLY_LINE
            # 正常续接时 pm_fin 仍为真实实例，不误报
            use_project_manager(monkeypatch, pm_fin)

        def helper_nullable(monkeypatch, pm: ProjectManager | None = None, pm2: Optional[ProjectManager] = None):
            monkeypatch.setattr("server.routers.projects.projects.get_project_manager", lambda: pm)
            monkeypatch.setattr("server.routers.projects.projects.get_project_manager", lambda: pm2)

        def helper_non_nullable(monkeypatch, pm: ProjectManager):
            monkeypatch.setattr("server.routers.projects.projects.get_project_manager", lambda: pm)

        def test_new_callable_and_nonlocal_closure_proof(monkeypatch, tmp_path):
            real_pm = ProjectManager(tmp_path)
            with patch(
                "server.routers.projects.projects.get_project_manager",
                new_callable=lambda **kw: lambda: None,
                return_value=real_pm,
            ):
                pass
            with patch(
                "server.routers.projects.projects.get_project_manager",
                return_value=real_pm,
                **{"side_effect": lambda: None},
            ):
                pass
            with patch(
                "server.routers.projects.projects.get_project_manager",
                return_value=lambda: ProjectManager(tmp_path),
                **{"side_effect": lambda: None},
            ):
                pass

            pm_mut = ProjectManager(tmp_path)
            monkeypatch.setattr("server.routers.projects.projects.get_project_manager", lambda: pm_mut)

            def mutate():
                nonlocal pm_mut
                pm_mut = MagicMock()

            mutate()

            pm_safe = ProjectManager(tmp_path)
            monkeypatch.setattr("server.routers.projects.projects.get_project_manager", lambda: pm_safe)

            def shadow_only():
                pm_safe = MagicMock()
                return pm_safe

            def mid_shadow():
                pm_safe = None

                def inner_mut():
                    nonlocal pm_safe
                    pm_safe = MagicMock()

                inner_mut()
                return pm_safe

            shadow_only()
            mid_shadow()

        def test_nested_function_inherits_outer_patch_alias():
            from unittest.mock import patch as p

            def inner():
                with p("lib.project.project_manager._PROJECT_MANAGER_STORE_SLOT"):
                    pass

            inner()
        """,
    )
    finally_line = next(
        idx
        for idx, line in enumerate(fixture.read_text(encoding="utf-8").splitlines(), start=1)
        if "FINALLY_LINE" in line
    )
    violations = audit_tests.audit(tmp_path, [tmp_path / "tests"])
    assert [(v.rule, v.target) for v in violations] == [
        ("INTEG-CORE-MOCK", "GenerationQueue|ProjectManager.load_project"),
        ("INTEG-CORE-MOCK", "use_project_manager(MagicMock)"),
        ("INTEG-CORE-MOCK", "use_project_manager(expr)"),
        ("INTEG-CORE-MOCK", "use_project_manager(pm)"),
        ("INTEG-CORE-MOCK", "use_project_manager(pm_comp)"),
        ("INTEG-CORE-MOCK", "ProjectManager.load_project"),
        ("INTEG-CORE-MOCK", "use_project_manager(pm)"),
        ("INTEG-CORE-MOCK", "use_project_manager(pm_fin)"),
        ("INTEG-CORE-MOCK", "server.routers.projects.projects.get_project_manager"),
        ("INTEG-CORE-MOCK", "server.routers.projects.projects.get_project_manager"),
        ("INTEG-CORE-MOCK", "server.routers.projects.projects.get_project_manager"),
        ("INTEG-CORE-MOCK", "server.routers.projects.projects.get_project_manager"),
        ("INTEG-CORE-MOCK", "server.routers.projects.projects.get_project_manager"),
        ("INTEG-CORE-MOCK", "server.routers.projects.projects.get_project_manager"),
        ("INTEG-PRIVATE-IMPORT", "server.routers._validators"),
        ("PRIVATE-PATCH", "lib.project.project_manager._PROJECT_MANAGER_STORE_SLOT"),
    ]
    pm_fin_lines = [v.line for v in violations if v.target == "use_project_manager(pm_fin)"]
    assert pm_fin_lines == [finally_line]


def test_cli_check_exit_codes(tmp_path: Path) -> None:
    _write(tmp_path, "tests/unit/test_clean.py", "def test_ok():\n    assert 1 == 1\n")
    assert audit_tests.main(["--root", str(tmp_path), "--baseline", "", "--check"]) == 0

    _write(tmp_path, "tests/unit/test_bad.py", "def test_priv(monkeypatch, x):\n    monkeypatch.setattr(x, '_p', 1)\n")
    assert audit_tests.main(["--root", str(tmp_path), "--baseline", "", "--check"]) == 1
