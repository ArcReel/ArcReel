import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.typography import format_markdown

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/lint_copy_rules.py"


class TypographyTest(unittest.TestCase):
    def test_spacing_and_idempotence(self):
        cases = [
            ("使用API等待3秒。", "使用 API 等待 3 秒。"),
            ("版本v2.0已发布，支持UTF-8和C++。", "版本 v2.0 已发布，支持 UTF-8 和 C++。"),
            ("容量为10GB，耗时200ms。", "容量为 10 GB，耗时 200 ms。"),
            ("温度为-25.0°C，增长50 %。", "温度为 -25.0 °C，增长 50%。"),
            ("旋转90 °后停止", "旋转 90° 后停止"),
            ("等待  3 秒 ，  再试。", "等待 3 秒，再试。"),
            ("正文  之间", "正文 之间"),
            ("运行`npm install`安装。", "运行 `npm install` 安装。"),
            ("执行``a`中文ID``命令。", "执行 ``a`中文ID`` 命令。"),
            ("参见[API](./中文API.md)说明。", "参见 [API](./中文API.md) 说明。"),
            ("参见[指南](https://example.org/中文ID)。", "参见[指南](https://example.org/中文ID)。"),
            ("使用Node.js开发", "使用 Node.js 开发"),
            ("- 使用API  \r\n  等待3秒", "- 使用 API  \r\n  等待 3 秒"),
            ("1. 检查API\n", "1. 检查 API\n"),
        ]
        for source, expected in cases:
            with self.subTest(source=source):
                result, _ = format_markdown(source)
                self.assertEqual(result, expected)
                self.assertEqual(format_markdown(result), (result, []))

    def test_protected_text(self):
        for text in (
            "\ufeff---\ntitle: 中文API\n---\n",
            "    使用API\n", "-     使用API\n      中文ID",
            "- - ```sh\n    使用API\n    ```",
            "> 调用API", "| 中文ID | 中文API |",
            "示例 `cat a |\n中文API\n内容`。", "`文档ID`",
            "[文档](./中文API.md)", "[doc]:\n  /中文API",
            "访问 /api/中文ID。", "文件 ./中文API.md", "中文API.md",
            "https://example.org/中文API", "name_中文ID", "用户ID=3",
            "豆瓣FM", "哔哩哔哩HD", "日本語のAPI", "中文API <!-- copy-lint-disable-line -->",
            '"中文ID": "中文API"', "参见[指南](./a(b)/中文API.md)",
            "```sh\n中文API\n```",
            '<span title="中文API">中文ID</span>', "<code>\n中文API\n</code>",
            "<!--\n中文API\n-->", "标题API\n---", "# 中文API",
        ):
            with self.subTest(text=text):
                self.assertEqual(format_markdown(text), (text, []))

    def test_url_punctuation_and_modulo(self):
        for text in (
            "请访问 https://example.com/文档（测试API）/a。",
            "访问 https://example.com/?q=中文，测试API#第2节。",
            "参见 www.example.com/中文（第2版）/API。",
            "将 10 % 3 的结果写入文件。", "计算 10 %3 和 10% 3。",
            "计算 10 % -3 的结果。",
        ):
            with self.subTest(text=text):
                self.assertEqual(format_markdown(text), (text, []))
        self.assertEqual(format_markdown("计算 10 % 3，增长50 %。")[0],
                         "计算 10 % 3，增长 50%。")

    def test_command_advice_excludes_protected_text(self):
        for option in ("--timeout 200ms", "--timeout=200ms", "-t 200ms", "-t200ms"):
            with self.subTest(option=option):
                text = f"请运行 {option} 后重试。"
                result, issues = format_markdown(text)
                self.assertEqual(result, text)
                self.assertEqual([(i.rule, i.col) for i in issues], [("T011", 5)])
                protected = f"请运行 `{option}` 后重试。"
                self.assertEqual(format_markdown(protected), (protected, []))
        self.assertEqual(format_markdown("请访问 https://example.com/--timeout=200ms")[1], [])

    def test_advice_only(self):
        text = "点击“保存”按钮...中文(说明)"
        result, issues = format_markdown(text)
        self.assertEqual(result, text)
        self.assertEqual({issue.rule for issue in issues}, {"T008", "T009", "T010"})

    def test_positions(self):
        _, issues = format_markdown("\n- 使用API")
        self.assertEqual([(i.line, i.col, i.rule) for i in issues], [(2, 5, "T001")])

    def test_only_edit_prose_in_mixed_document(self):
        header = "\ufeff---\r\ntitle: 中文API\r\n---\r\n"
        code = "\r\n\r\n```sh\r\necho 中文API\r\n```\r\n"
        source = "用`中文ID`查询[API](./中文API.md)数据，等待3秒。"
        expected = "用 `中文ID` 查询 [API](./中文API.md) 数据，等待 3 秒。"
        self.assertEqual(format_markdown(header + source + code)[0], header + expected + code)


class TypographyCliTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "example.md"
        self.source = "\ufeff使用API  \r\n等待3秒".encode()
        self.path.write_bytes(self.source)

    def cli(self, *args):
        return subprocess.run([sys.executable, "-B", str(SCRIPT), *args],
                              cwd=self.root, capture_output=True, text=True)

    def test_preview_check_and_write(self):
        for args, code in [(("--typography", "."), 0), (("--typography", "--strict", "."), 2),
                           (("--diff",), 2), (("--fix",), 2)]:
            self.assertEqual(self.cli(*args).returncode, code)
            self.assertEqual(self.path.read_bytes(), self.source)
        preview = self.cli("--fix", "--diff", ".")
        self.assertEqual(preview.returncode, 0)
        self.assertIn("+等待 3 秒", preview.stdout)
        self.assertEqual(self.path.read_bytes(), self.source)
        self.path.chmod(0o640)
        self.assertEqual(self.cli("--fix", ".").returncode, 0)
        self.assertEqual(self.path.read_bytes(), "\ufeff使用 API  \r\n等待 3 秒".encode())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)
        self.assertEqual(self.cli("--fix", "--diff", ".").stdout, "")

    def test_write_preserves_technical_literals(self):
        protected = ("请访问 https://example.com/文档（测试API）/a。\n"
                     "请运行 --timeout 200ms 后重试。\n"
                     "将 10 % 3 的结果写入文件。\n")
        source = protected + "耗时200ms，增长50 %。"
        self.path.write_text(source, encoding="utf-8")
        preview = self.cli("--fix", "--diff", self.path)
        self.assertIn("T011", preview.stderr)
        self.assertIn("+耗时 200 ms，增长 50%。", preview.stdout)
        self.assertEqual(self.path.read_text(encoding="utf-8"), source)
        result = self.cli("--fix", self.path)
        self.assertEqual(result.returncode, 0)
        self.assertIn("T011", result.stdout)
        self.assertEqual(self.path.read_text(encoding="utf-8"), protected + "耗时 200 ms，增长 50%。")
        self.assertEqual(self.cli("--fix", "--diff", self.path).stdout, "")
        self.assertEqual(self.cli("--strict", self.path).returncode, 2)

    def test_strict_adds_typography_to_default_lint(self):
        self.path.write_text("耗时200ms。", encoding="utf-8")
        self.assertEqual(self.cli(self.path).returncode, 0)
        strict = self.cli("--strict", self.path)
        self.assertEqual(strict.returncode, 2)
        self.assertIn("T006", strict.stdout)

    def test_failed_preflight(self):
        for name in ("missing.md", "z.md", "link.md", "script.py"):
            target = self.root / name
            if name == "link.md":
                target.symlink_to(self.path)
            elif name != "missing.md":
                target.write_bytes(b"\xff" if name == "z.md" else self.source)
            self.assertEqual(self.cli("--fix", self.path, target).returncode, 1)
            self.assertEqual(self.path.read_bytes(), self.source)

    def test_manual_review_survives_fix(self):
        self.path.write_text("调用API...", encoding="utf-8")
        result = self.cli("--strict", "--fix", self.path)
        self.assertEqual(result.returncode, 2)
        self.assertIn("T009", result.stdout)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "调用 API...")

    def test_strict_and_project_exceptions(self):
        self.path.write_text("项目ABC\n使用API", encoding="utf-8")
        self.assertEqual(self.cli("--strict", self.path).returncode, 2)
        self.assertEqual(self.cli("--fix", "--keep", "项目ABC", self.path).returncode, 0)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "项目ABC\n使用 API")
        self.assertEqual(self.cli("--strict", "--keep", "项目ABC", self.path).returncode, 0)
