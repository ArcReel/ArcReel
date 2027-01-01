import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

from scripts.format_release_notes import (
    CHANGES_END,
    CHANGES_START,
    DOWNLOADS_END,
    DOWNLOADS_START,
    ReleaseAsset,
    format_release_body,
    main,
)

_REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_publish_release_notes() -> ModuleType:
    script_path = _REPO_ROOT / ".agents/skills/publish-release/scripts/release_notes.py"
    spec = importlib.util.spec_from_file_location("_test_publish_release_notes", script_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_SAMPLE_ASSETS = [
    ReleaseAsset(
        name="ArcReel-1.0.0-arm64.dmg",
        size_bytes=322_369_802,
        download_url="https://github.com/ArcReel/ArcReel/releases/download/v1.0.0/ArcReel-1.0.0-arm64.dmg",
    ),
    ReleaseAsset(
        name="ArcReel-1.0.0-x64-setup.exe",
        size_bytes=312_513_227,
        download_url="https://github.com/ArcReel/ArcReel/releases/download/v1.0.0/ArcReel-1.0.0-x64-setup.exe",
    ),
    ReleaseAsset(
        name="SHA256SUMS.txt",
        size_bytes=278,
        download_url="https://github.com/ArcReel/ArcReel/releases/download/v1.0.0/SHA256SUMS.txt",
    ),
]


def test_prepends_downloads_and_collapses_commit_sections_when_highlights_present() -> None:
    raw = """\
## [1.0.0](https://github.com/ArcReel/ArcReel/compare/v0.40.0...v1.0.0) (2026-12-23)


### 🌟 版本亮点

* **四阶段工作台：** 统一为脚本、资产、分镜、剪辑。

> **升级提示**
>
> * 请先备份数据目录。

### ✨ 新功能

* **agent:** 支持一键安装 CLI ([ba2e2d5](https://github.com/ArcReel/ArcReel/commit/ba2e2d5))
* **desktop:** 新增桌面端安装包 ([0100d8a](https://github.com/ArcReel/ArcReel/commit/0100d8a))

### 🐛 Bug 修复

* **db:** 修复旧库升级失败 ([b59331e](https://github.com/ArcReel/ArcReel/commit/b59331e))
"""
    formatted = format_release_body(raw, tag="v1.0.0", repo="ArcReel/ArcReel", assets=_SAMPLE_ASSETS)

    assert formatted.index("### 桌面版下载（Beta）") < formatted.index("### 🌟 版本亮点")
    assert formatted.index("### 🌟 版本亮点") < formatted.index("<details>")
    assert "ArcReel-1.0.0-arm64.dmg" in formatted
    assert "(307 MB)" in formatted
    assert "ArcReel-1.0.0-x64-setup.exe" in formatted
    assert "(298 MB)" in formatted
    assert "[arc-reel.com](https://arc-reel.com)" in formatted
    assert "[SHA256SUMS.txt](https://github.com/ArcReel/ArcReel/releases/download/v1.0.0/SHA256SUMS.txt)" in formatted
    assert "`docker pull arcreel/arcreel:1.0.0`" in formatted
    assert "> **升级提示**" in formatted.split("<details>")[0]
    assert "<summary>展开完整变更记录（共 3 项：新功能 2、Bug 修复 1）</summary>" in formatted
    assert "[CHANGELOG.md](https://github.com/ArcReel/ArcReel/blob/v1.0.0/CHANGELOG.md)" in formatted
    assert "[代码对比](https://github.com/ArcReel/ArcReel/compare/v0.40.0...v1.0.0)" in formatted


def test_keeps_short_patch_release_expanded_without_highlights() -> None:
    raw = """\
## [1.0.1](https://github.com/ArcReel/ArcReel/compare/v1.0.0...v1.0.1) (2026-12-25)

### 🐛 Bug 修复

* **agent:** 修复重启后租约未释放
* **studio:** 修复字幕保存失败
"""
    formatted = format_release_body(raw, tag="v1.0.1", repo="ArcReel/ArcReel", assets=_SAMPLE_ASSETS)

    assert "<details>" not in formatted
    assert formatted.index("### 桌面版下载（Beta）") < formatted.index("### 🐛 Bug 修复")


def test_collapses_long_release_without_highlights_over_threshold() -> None:
    bullets = "\n".join(f"* **fix-{i}:** 修复问题 {i}" for i in range(25))
    raw = f"""\
## [1.1.0](https://github.com/ArcReel/ArcReel/compare/v1.0.0...v1.1.0) (2026-12-28)

### 🐛 Bug 修复

{bullets}
"""
    formatted = format_release_body(raw, tag="v1.1.0", repo="ArcReel/ArcReel")

    assert DOWNLOADS_START not in formatted
    assert "<summary>展开完整变更记录（共 25 项：Bug 修复 25）</summary>" in formatted


def test_keeps_breaking_changes_outside_details() -> None:
    bullets = "\n".join(f"* **feat-{i}:** 功能 {i}" for i in range(22))
    raw = f"""\
## [2.0.0](https://github.com/ArcReel/ArcReel/compare/v1.0.0...v2.0.0) (2027-01-01)

### ⚠️ BREAKING CHANGES

* 移除旧版配置键。

### ✨ 新功能

{bullets}
"""
    formatted = format_release_body(raw, tag="v2.0.0", repo="ArcReel/ArcReel")

    before_details, after_details = formatted.split("<details>", 1)
    assert "### ⚠️ BREAKING CHANGES" in before_details
    assert "### ✨ 新功能" in after_details


def test_idempotent_across_initial_release_and_later_asset_upload() -> None:
    raw = """\
## [1.0.0](https://github.com/ArcReel/ArcReel/compare/v0.40.0...v1.0.0) (2026-12-23)

### 🌟 版本亮点

* 桌面端公测。

### ✨ 新功能

* **desktop:** 支持桌面打包
"""
    after_release_please = format_release_body(raw, tag="v1.0.0", repo="ArcReel/ArcReel", assets=())
    assert DOWNLOADS_START not in after_release_please
    assert CHANGES_START in after_release_please

    after_desktop_upload = format_release_body(
        after_release_please,
        tag="v1.0.0",
        repo="ArcReel/ArcReel",
        assets=_SAMPLE_ASSETS,
    )
    direct = format_release_body(raw, tag="v1.0.0", repo="ArcReel/ArcReel", assets=_SAMPLE_ASSETS)
    rerun = format_release_body(
        after_desktop_upload,
        tag="v1.0.0",
        repo="ArcReel/ArcReel",
        assets=_SAMPLE_ASSETS,
    )

    assert after_desktop_upload == direct
    assert rerun == direct
    assert direct.count(DOWNLOADS_START) == 1
    assert direct.count(DOWNLOADS_END) == 1
    assert direct.count(CHANGES_START) == 1
    assert direct.count(CHANGES_END) == 1


def test_cli_reads_local_assets_dir_and_writes_output(tmp_path: Path) -> None:
    assets_dir = tmp_path / "release"
    assets_dir.mkdir()
    (assets_dir / "ArcReel-1.0.1-arm64.dmg").write_bytes(b"a" * (2 * 1024 * 1024))
    (assets_dir / "ArcReel-1.0.1-x64-setup.exe").write_bytes(b"b" * (3 * 1024 * 1024))
    (assets_dir / "SHA256SUMS.txt").write_text("abc  ArcReel-1.0.1-arm64.dmg\n", encoding="utf-8")
    (assets_dir / "latest-mac.yml").write_text("version: 1.0.1\n", encoding="utf-8")

    input_file = tmp_path / "in.md"
    output_file = tmp_path / "out.md"
    input_file.write_text(
        "## [1.0.1](https://github.com/ArcReel/ArcReel/compare/v1.0.0...v1.0.1) (2026-12-25)\n\n"
        "### 🐛 Bug 修复\n\n* 修复崩溃\n",
        encoding="utf-8",
    )

    exit_code = main(
        [
            "--tag",
            "v1.0.1",
            "--repo",
            "ArcReel/ArcReel",
            "--assets-dir",
            str(assets_dir),
            "--input-file",
            str(input_file),
            "--output-file",
            str(output_file),
        ]
    )

    assert exit_code == 0
    rendered = output_file.read_text(encoding="utf-8")
    assert (
        "[ArcReel-1.0.1-arm64.dmg](https://github.com/ArcReel/ArcReel/releases/download/v1.0.1/ArcReel-1.0.1-arm64.dmg) (2 MB)"
        in rendered
    )
    assert (
        "[ArcReel-1.0.1-x64-setup.exe](https://github.com/ArcReel/ArcReel/releases/download/v1.0.1/ArcReel-1.0.1-x64-setup.exe) (3 MB)"
        in rendered
    )
    assert "latest-mac.yml" not in rendered


def test_publish_release_notes_preserves_downloads_and_collapsed_changes() -> None:
    release_notes = _load_publish_release_notes()
    bullets = "\n".join(f"* **perf-{i}:** 优化项 {i}" for i in range(22))
    raw_release = f"""\
## [1.1.0](https://github.com/ArcReel/ArcReel/compare/v1.0.0...v1.1.0) (2026-12-25)

### ⚡ 性能优化

{bullets}
"""
    block_v1 = [
        "### 🌟 版本亮点",
        "",
        "* **性能与流畅度：** 优化了大项目启动和导出速度。",
        "",
        "> **升级提示**",
        ">",
        "> * 无需手动迁移。",
    ]
    block_v2 = [
        "### 🌟 版本亮点",
        "",
        "* **性能与流畅度：** 优化了大项目启动、预览和导出速度，并支持预览 `<details>` 标签。",
    ]

    def apply_highlights(body: str, version: str, block: list[str], assets) -> str:
        tag = f"v{version}"
        updated = release_notes.with_release_block(
            body, version, block, tag=tag, repo="ArcReel/ArcReel", assets=assets, root=_REPO_ROOT
        )
        release_notes.verify_release_body(
            updated,
            version,
            block,
            tag=tag,
            repo="ArcReel/ArcReel",
            assets=assets,
            where=f"GitHub Release {tag}",
            root=_REPO_ROOT,
        )
        return updated

    # 1) release-please 刚发版（已折叠，尚无桌面安装包）后写入亮点
    after_release_please = format_release_body(raw_release, tag="v1.1.0", repo="ArcReel/ArcReel", assets=())
    with_highlights_no_assets = apply_highlights(after_release_please, "1.1.0", block_v1, ())
    assert with_highlights_no_assets.count(CHANGES_START) == 1
    assert with_highlights_no_assets.count(CHANGES_END) == 1
    assert with_highlights_no_assets.count("<details>") == 1
    assert with_highlights_no_assets.count("</details>") == 1
    assert with_highlights_no_assets.index("### 🌟 版本亮点") < with_highlights_no_assets.index("<details>")

    # 2) Desktop release 随后上传安装包并重跑 format_release_notes：下载表在顶部，亮点与折叠完整保留
    after_desktop = format_release_body(
        with_highlights_no_assets,
        tag="v1.1.0",
        repo="ArcReel/ArcReel",
        assets=_SAMPLE_ASSETS,
    )
    assert after_desktop.index("### 桌面版下载（Beta）") < after_desktop.index("### 🌟 版本亮点")
    assert after_desktop.index("### 🌟 版本亮点") < after_desktop.index("<details>")
    assert after_desktop.count(DOWNLOADS_START) == 1
    assert after_desktop.count(CHANGES_START) == 1
    assert after_desktop.count("</details>") == 1

    # 3) 已有桌面下载表和亮点时再次替换亮点（含行内 `<details>` 示例）：保留下载表与折叠块，亮点原位更新
    replaced = apply_highlights(after_desktop, "1.1.0", block_v2, _SAMPLE_ASSETS)
    assert replaced.index("### 桌面版下载（Beta）") < replaced.index("### 🌟 版本亮点")
    assert replaced.index("### 🌟 版本亮点") < replaced.index(CHANGES_START)
    assert "支持预览 `<details>` 标签。" in replaced
    assert "无需手动迁移。" not in replaced
    assert replaced == format_release_body(replaced, tag="v1.1.0", repo="ArcReel/ArcReel", assets=_SAMPLE_ASSETS)

    # 3b) 若写入期间并发补传了新安装包，verify_release_body 能捕获过期的下载表
    partial_body = release_notes.with_release_block(
        after_release_please,
        "1.1.0",
        block_v2,
        tag="v1.1.0",
        repo="ArcReel/ArcReel",
        assets=_SAMPLE_ASSETS[:1],
        root=_REPO_ROOT,
    )
    with pytest.raises(SystemExit, match="格式与当前资产或托管块不一致"):
        release_notes.verify_release_body(
            partial_body,
            "1.1.0",
            block_v2,
            tag="v1.1.0",
            repo="ArcReel/ArcReel",
            assets=_SAMPLE_ASSETS,
            where="GitHub Release v1.1.0",
            root=_REPO_ROOT,
        )

    # 4) 短补丁版原本未折叠，含前言与独立二级章节（如「## 已知问题」），加亮点后自动折叠明细并保留前言与二级章节
    short_raw = """\
## [1.1.1](https://github.com/ArcReel/ArcReel/compare/v1.1.0...v1.1.1) (2026-12-26)

> 本版为热修复版本。

### 🐛 Bug 修复

* **studio:** 修复保存失败

## 已知问题

* 某已知问题待后续修复。
"""
    short_formatted = format_release_body(short_raw, tag="v1.1.1", repo="ArcReel/ArcReel", assets=_SAMPLE_ASSETS)
    assert "> 本版为热修复版本。" in short_formatted
    assert short_formatted.index(CHANGES_END) < short_formatted.index("## 已知问题")
    short_with_highlights = apply_highlights(short_formatted, "1.1.1", block_v2, _SAMPLE_ASSETS)
    assert short_with_highlights.index("> 本版为热修复版本。") < short_with_highlights.index("### 🌟 版本亮点")
    assert short_with_highlights.index(CHANGES_END) < short_with_highlights.index("## 已知问题")
    assert short_with_highlights.count(DOWNLOADS_START) == 1


def test_local_release_body_can_fetch_remote_downloads(tmp_path, monkeypatch, capsys):
    from scripts import format_release_notes

    source = tmp_path / "notes.md"
    source.write_text("## [1.0.0]\n\n* local change\n", encoding="utf-8")
    monkeypatch.setattr(format_release_notes, "_gh_release_view", lambda tag, repo: ("remote body", _SAMPLE_ASSETS))
    assert main(["--repo", "ArcReel/ArcReel", "--tag", "v1.0.0", "--input-file", str(source), "--fetch-assets"]) == 0
    output = capsys.readouterr().out
    assert "local change" in output
    assert "remote body" not in output
    assert _SAMPLE_ASSETS[0].download_url in output


def test_release_worktree_uses_the_revision_of_the_read_changelog(tmp_path, monkeypatch):
    import shutil
    from argparse import Namespace

    notes = _load_publish_release_notes()
    monkeypatch.chdir(tmp_path)
    (tmp_path / "scripts").mkdir()
    shutil.copy(_REPO_ROOT / "scripts/format_release_notes.py", tmp_path / "scripts")
    block = tmp_path / "highlights.md"
    block.write_text("### 🌟 版本亮点\n\n* 新功能\n", encoding="utf-8")
    changelog = "## [1.0.0]\n\n### Features\n\n* change\n"
    path = tmp_path / "CHANGELOG.md"
    path.write_text(changelog, encoding="utf-8")

    notes.run("git", "init", "-q", "-b", "main")
    notes.run("git", "config", "user.name", "test")
    notes.run("git", "config", "user.email", "test@example.com")
    notes.run("git", "config", "commit.gpgsign", "false")
    notes.run("git", "remote", "add", "origin", ".")
    notes.run("git", "add", "CHANGELOG.md")
    notes.run("git", "commit", "-qm", "base")
    original = notes.run("git", "rev-parse", "HEAD")

    def fetch_release(tag, root):
        path.write_text(changelog + "* concurrent change\n", encoding="utf-8")
        notes.run("git", "commit", "-aqm", "concurrent change")
        notes.run("git", "fetch", "origin", "main")
        return changelog, []

    def inspect_candidate(worktree):
        assert notes.run("git", "rev-parse", "HEAD^", cwd=worktree) == original
        assert "* 新功能" in (worktree / "CHANGELOG.md").read_text(encoding="utf-8")
        raise SystemExit("stop before push")

    monkeypatch.setattr(notes, "origin_repo", lambda: "ArcReel/ArcReel")
    monkeypatch.setattr(notes, "fetch_release", fetch_release)
    monkeypatch.setattr(notes, "push_main", inspect_candidate)
    with pytest.raises(SystemExit, match="stop before push"):
        notes.cmd_apply(Namespace(version="1.0.0", block=block, dry_run=False))
