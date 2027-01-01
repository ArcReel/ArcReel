import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

DOWNLOADS_START = "<!-- arcreel-downloads:start -->"
DOWNLOADS_END = "<!-- arcreel-downloads:end -->"
CHANGES_START = "<!-- arcreel-changes:start -->"
CHANGES_END = "<!-- arcreel-changes:end -->"
CHANGES_BODY_START = "<!-- arcreel-changes-body:start -->"
CHANGES_BODY_END = "<!-- arcreel-changes-body:end -->"

DEFAULT_COLLAPSE_THRESHOLD = 20
WEBSITE_URL = "https://arc-reel.com"

COMMIT_SECTION_LABELS: dict[str, str] = {
    "✨ 新功能": "新功能",
    "Features": "新功能",
    "🐛 Bug 修复": "Bug 修复",
    "Bug Fixes": "Bug 修复",
    "⚡ 性能优化": "性能优化",
    "Performance Improvements": "性能优化",
    "♻️ 重构": "重构",
    "Code Refactoring": "重构",
    "📚 文档": "文档",
    "Documentation": "文档",
    "↩️ 回滚": "回滚",
    "Reverts": "回滚",
    "Miscellaneous Chores": "杂项",
    "Miscellaneous": "杂项",
}

_VERSION_HEADER_RE = re.compile(r"^##\s+\[[^\]]+\]\(([^)]+)\)[^\n]*$")
_COMPARE_URL_RE = re.compile(r"^https?://[^\s)]+/compare/[^\s)]+$")
_DOWNLOADS_BLOCK_RE = re.compile(
    rf"{re.escape(DOWNLOADS_START)}.*?{re.escape(DOWNLOADS_END)}\s*",
    re.DOTALL,
)
_CHANGES_BLOCK_RE = re.compile(
    rf"{re.escape(CHANGES_START)}.*?{re.escape(CHANGES_BODY_START)}\n?(.*?)\n?{re.escape(CHANGES_BODY_END)}.*?{re.escape(CHANGES_END)}",
    re.DOTALL,
)
_SECTION_SPLIT_RE = re.compile(r"(?m)^(?=#{2,3}\s+)")
_BULLET_LINE_RE = re.compile(r"(?m)^[*-]\s+")


@dataclass(frozen=True)
class ReleaseAsset:
    name: str
    size_bytes: int
    download_url: str


def _format_size(size_bytes: int) -> str:
    if size_bytes >= 1024 * 1024:
        return f"{round(size_bytes / (1024 * 1024))} MB"
    if size_bytes >= 1024:
        return f"{round(size_bytes / 1024)} KB"
    return f"{size_bytes} B"


def strip_managed_wrappers(body: str) -> str:
    normalized = body.replace("\r\n", "\n").replace("\r", "\n")
    normalized = _DOWNLOADS_BLOCK_RE.sub("", normalized)
    normalized = _CHANGES_BLOCK_RE.sub(lambda m: m.group(1).strip(), normalized)
    return normalized.strip()


def _extract_version_header(text: str) -> tuple[str | None, str | None, str]:
    lines = text.splitlines()
    if not lines:
        return None, None, ""
    first = lines[0].strip()
    match = _VERSION_HEADER_RE.match(first)
    if match:
        candidate_url = match.group(1).strip()
        compare_url = candidate_url if _COMPARE_URL_RE.match(candidate_url) else None
        rest = "\n".join(lines[1:]).strip()
        return first, compare_url, rest
    if first.startswith("## "):
        return first, None, "\n".join(lines[1:]).strip()
    return None, None, text.strip()


def _render_downloads_block(*, tag: str, repo: str, assets: Sequence[ReleaseAsset]) -> str | None:
    macos_assets = sorted((a for a in assets if a.name.endswith(".dmg")), key=lambda a: a.name)
    windows_assets = sorted((a for a in assets if a.name.endswith(".exe")), key=lambda a: a.name)
    if not macos_assets and not windows_assets:
        return None

    checksum_asset = next((a for a in assets if a.name == "SHA256SUMS.txt"), None)
    rows: list[str] = [
        "| 平台 | 安装包 | 说明 |",
        "| --- | --- | --- |",
    ]
    for asset in macos_assets:
        size = _format_size(asset.size_bytes)
        rows.append(
            f"| macOS (Apple Silicon) | [{asset.name}]({asset.download_url}) ({size}) | 已签名并经 Apple 公证，仅支持 arm64 |"
        )
    for asset in windows_assets:
        size = _format_size(asset.size_bytes)
        rows.append(
            f"| Windows (x64) | [{asset.name}]({asset.download_url}) ({size}) | 暂未签名，首次运行可能触发 SmartScreen 提示 |"
        )

    docker_tag = tag.lstrip("v") or tag
    docker_image = f"{repo.lower()}:{docker_tag}"
    footer_parts = [f"官网镜像下载（R2）：[arc-reel.com]({WEBSITE_URL})"]
    if checksum_asset is not None:
        footer_parts.append(f"校验文件：[{checksum_asset.name}]({checksum_asset.download_url})")
    footer_parts.append(f"Docker：`docker pull {docker_image}`")

    lines = [
        DOWNLOADS_START,
        "### 桌面版下载（Beta）",
        "",
        *rows,
        "",
        " · ".join(footer_parts),
        DOWNLOADS_END,
    ]
    return "\n".join(lines)


def _split_sections(rest: str) -> tuple[str, list[str], list[tuple[str, str]], list[str]]:
    if not rest:
        return "", [], [], []

    parts = [p.strip() for p in _SECTION_SPLIT_RE.split(rest) if p.strip()]
    preamble = ""
    kept_sections: list[str] = []
    commit_sections: list[tuple[str, str]] = []
    trailing_sections: list[str] = []

    for idx, part in enumerate(parts):
        if idx == 0 and not part.startswith(("## ", "### ")):
            preamble = part
            continue
        if part.startswith("## "):
            if commit_sections:
                trailing_sections.append(part)
            else:
                kept_sections.append(part)
            continue
        heading = part.splitlines()[0].removeprefix("### ").strip()
        label = COMMIT_SECTION_LABELS.get(heading)
        if label is not None:
            commit_sections.append((label, part))
        elif commit_sections and trailing_sections:
            trailing_sections.append(part)
        else:
            kept_sections.append(part)

    return preamble, kept_sections, commit_sections, trailing_sections


def _render_collapsed_changes(
    *,
    tag: str,
    repo: str,
    compare_url: str | None,
    commit_sections: Sequence[tuple[str, str]],
) -> str:
    counts_by_label: dict[str, int] = {}
    total = 0
    for label, section in commit_sections:
        count = len(_BULLET_LINE_RE.findall(section))
        total += count
        if count > 0:
            counts_by_label[label] = counts_by_label.get(label, 0) + count

    if counts_by_label:
        breakdown = "、".join(f"{label} {count}" for label, count in counts_by_label.items())
        summary = f"展开完整变更记录（共 {total} 项：{breakdown}）"
    else:
        summary = "展开完整变更记录"

    changelog_url = f"https://github.com/{repo}/blob/{quote(tag)}/CHANGELOG.md"
    if compare_url:
        footer = f"完整记录见 [CHANGELOG.md]({changelog_url}) 与 [代码对比]({compare_url})。"
    else:
        footer = f"完整记录见 [CHANGELOG.md]({changelog_url})。"

    inner = "\n\n".join(section for _, section in commit_sections)
    return "\n".join(
        [
            CHANGES_START,
            "<details>",
            f"<summary>{summary}</summary>",
            "",
            CHANGES_BODY_START,
            inner,
            CHANGES_BODY_END,
            "",
            "</details>",
            "",
            footer,
            CHANGES_END,
        ]
    )


def format_release_body(
    body: str,
    *,
    tag: str,
    repo: str,
    assets: Sequence[ReleaseAsset] = (),
    collapse_threshold: int = DEFAULT_COLLAPSE_THRESHOLD,
) -> str:
    unwrapped = strip_managed_wrappers(body)
    header, compare_url, rest = _extract_version_header(unwrapped)
    preamble, kept_sections, commit_sections, trailing_sections = _split_sections(rest)

    blocks: list[str] = []
    if header:
        blocks.append(header)

    downloads_block = _render_downloads_block(tag=tag, repo=repo, assets=assets)
    if downloads_block:
        blocks.append(downloads_block)

    if preamble:
        blocks.append(preamble)
    blocks.extend(kept_sections)

    if commit_sections:
        total_bullets = sum(len(_BULLET_LINE_RE.findall(section)) for _, section in commit_sections)
        has_editorial_content = bool(preamble or kept_sections)
        if has_editorial_content or total_bullets > collapse_threshold:
            blocks.append(
                _render_collapsed_changes(
                    tag=tag,
                    repo=repo,
                    compare_url=compare_url,
                    commit_sections=commit_sections,
                )
            )
        else:
            blocks.extend(section for _, section in commit_sections)

    blocks.extend(trailing_sections)

    return "\n\n".join(blocks).rstrip() + ("\n" if blocks else "")


def load_assets_from_dir(assets_dir: Path, *, tag: str, repo: str) -> list[ReleaseAsset]:
    assets: list[ReleaseAsset] = []
    encoded_tag = quote(tag)
    for path in sorted(assets_dir.iterdir()):
        if not path.is_file():
            continue
        if not (path.name.endswith((".dmg", ".exe")) or path.name == "SHA256SUMS.txt"):
            continue
        url = f"https://github.com/{repo}/releases/download/{encoded_tag}/{quote(path.name)}"
        assets.append(ReleaseAsset(name=path.name, size_bytes=path.stat().st_size, download_url=url))
    return assets


def _gh_executable() -> str:
    gh = shutil.which("gh")
    if gh is None:
        raise FileNotFoundError("gh CLI not found on PATH")
    return gh


def parse_release_assets(raw_assets: Sequence[object]) -> list[ReleaseAsset]:
    assets: list[ReleaseAsset] = []
    for item in raw_assets:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        url = str(item.get("url") or "")
        size_raw = item.get("size") or 0
        size = int(size_raw) if isinstance(size_raw, int | float | str) else 0
        if name and url:
            assets.append(ReleaseAsset(name=name, size_bytes=size, download_url=url))
    return assets


def _gh_release_view(tag: str, repo: str) -> tuple[str, list[ReleaseAsset]]:
    output = subprocess.check_output(
        [_gh_executable(), "release", "view", tag, "--repo", repo, "--json", "body,assets"],
        text=True,
    )
    payload = json.loads(output)
    body = str(payload.get("body") or "")
    raw_assets = payload.get("assets") or []
    return body, parse_release_assets(raw_assets if isinstance(raw_assets, list) else [])


def _gh_release_edit(tag: str, repo: str, body: str) -> None:
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", delete=False) as tmp:
        tmp.write(body)
        tmp_path = Path(tmp.name)
    try:
        subprocess.run(
            [_gh_executable(), "release", "edit", tag, "--repo", repo, "--notes-file", str(tmp_path)],
            check=True,
        )
    finally:
        tmp_path.unlink(missing_ok=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Format GitHub Release notes with top download links and collapsible commit lists."
    )
    parser.add_argument("--tag", required=True, help="Release tag name, e.g. v1.0.0")
    parser.add_argument("--repo", required=True, help="GitHub repository in owner/name form")
    parser.add_argument("--assets-dir", type=Path, help="Local directory containing uploaded release assets")
    parser.add_argument("--fetch-assets", action="store_true", help="Read uploaded assets from the GitHub Release")
    parser.add_argument("--input-file", type=Path, help="Read release body from a local file instead of GitHub")
    parser.add_argument("--output-file", type=Path, help="Write formatted release body to a local file")
    parser.add_argument(
        "--collapse-threshold",
        type=int,
        default=DEFAULT_COLLAPSE_THRESHOLD,
        help="Collapse commit list when bullet count exceeds this threshold without manual highlights",
    )
    parser.add_argument("--apply", action="store_true", help="Update the GitHub Release body when it changes")
    args = parser.parse_args(argv)

    remote_body, remote_assets = (
        _gh_release_view(args.tag, args.repo) if args.input_file is None or args.fetch_assets else ("", [])
    )
    current_body = args.input_file.read_text(encoding="utf-8") if args.input_file is not None else remote_body
    assets = remote_assets if args.fetch_assets else []

    if args.assets_dir is not None:
        assets = load_assets_from_dir(args.assets_dir, tag=args.tag, repo=args.repo)

    formatted = format_release_body(
        current_body,
        tag=args.tag,
        repo=args.repo,
        assets=assets,
        collapse_threshold=args.collapse_threshold,
    )

    if args.output_file is not None:
        args.output_file.write_text(formatted, encoding="utf-8")
        return 0

    if args.apply:
        if formatted.strip() != current_body.replace("\r\n", "\n").strip():
            _gh_release_edit(args.tag, args.repo, formatted)
        return 0

    sys.stdout.write(formatted)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
