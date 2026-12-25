#!/usr/bin/env python3
"""
数据迁移脚本：将现有项目的 characters 从剧本迁移到 project.json

使用方法：
    python scripts/migrate_to_project_json.py <项目名>
    python scripts/migrate_to_project_json.py --all  # 迁移所有项目
"""

import argparse
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from lib.infra.data_root_layout import PROJECT_NAME_PATTERN, DataRootLayout
from lib.project.project_manager import ProjectManager


def _episode_number(stem: str) -> int:
    match = re.search(r"(?:episode|chapter)_?([0-9]+)", stem, re.IGNORECASE)
    if match:
        return max(1, int(match.group(1)))
    # 旧文件名可能含年份，如 novel_2025_02_text。只用独立的数字段推断集号。
    for part in stem.split("_"):
        if part.isascii() and part.isdecimal() and not re.fullmatch(r"[1-9][0-9]{3}", part):
            return max(1, int(part))
    return 1


def migrate_project(pm: ProjectManager, project_name: str, dry_run: bool = False) -> bool:
    """
    迁移单个项目

    Args:
        pm: ProjectManager 实例
        project_name: 项目名称
        dry_run: 是否只预览不执行

    Returns:
        是否成功
    """
    print(f"\n{'=' * 50}")
    print(f"迁移项目: {project_name}")
    print("=" * 50)

    try:
        project_dir = pm.get_project_path(project_name)
    except FileNotFoundError:
        print(f"  ❌ 项目不存在: {project_name}")
        return False

    project_file = project_dir / "project.json"
    if project_file.exists():
        print("  ⚠️  project.json 已存在，跳过迁移")
        print(f"  如需重新迁移，请先删除 {project_file}")
        return True

    scripts_dir = project_dir / "scripts"
    all_characters = {}
    episodes = []
    seen_episodes: dict[int, str] = {}
    script_files = list(scripts_dir.glob("*.json")) if scripts_dir.exists() else []

    if not script_files:
        print("  ⚠️  未找到剧本文件")

    for script_file in sorted(script_files):
        print(f"\n  📖 处理剧本: {script_file.name}")
        episode_num = _episode_number(script_file.stem)
        if episode_num in seen_episodes:
            print(f"  ❌ 第 {episode_num} 集编号冲突，请检查 {seen_episodes[episode_num]} 和 {script_file.name}")
            return False
        seen_episodes[episode_num] = script_file.name

        with open(script_file, encoding="utf-8") as f:
            script = json.load(f)

        characters = script.get("characters", {})
        for name, char_data in characters.items():
            if name not in all_characters:
                all_characters[name] = char_data.copy()
                print(f"      👤 发现角色: {name}")
            else:
                if char_data.get("character_sheet") and not all_characters[name].get("character_sheet"):
                    all_characters[name] = char_data.copy()
                    print(f"      👤 更新角色: {name} (有资产图)")

        novel_info = script.get("novel", {})
        scenes_count = len(script.get("scenes", []))

        episodes.append(
            {
                "episode": episode_num,
                "title": novel_info.get("chapter", script_file.stem),
                "script_file": f"scripts/{script_file.name}",
            }
        )
        print(f"      📺 剧集 {episode_num}: {scenes_count} 个场景")

    episodes.sort(key=lambda ep: ep["episode"])

    project_title = project_name
    if script_files:
        with open(script_files[0], encoding="utf-8") as f:
            first_script = json.load(f)
            project_title = first_script.get("novel", {}).get("title", project_name)

    project_data = {
        "title": project_title,
        "style": "",
        "episodes": episodes,
        "characters": all_characters,
        "clues": {},
        "metadata": {
            "created_at": datetime.now(UTC).isoformat(),
            "updated_at": datetime.now(UTC).isoformat(),
            "migrated_from": "script_based_characters",
        },
    }

    completed_chars = 0
    for char_data in all_characters.values():
        sheet = char_data.get("character_sheet")
        if sheet:
            sheet_path = project_dir / sheet
            if sheet_path.exists():
                completed_chars += 1

    clues_dir = project_dir / "clues"
    if not clues_dir.exists():
        if not dry_run:
            clues_dir.mkdir(parents=True, exist_ok=True)
        print("\n  📁 创建目录: clues/")

    print("\n  📊 迁移摘要:")
    print(f"      - 角色: {len(all_characters)} 个 ({completed_chars} 个有资产图)")
    print(f"      - 剧集: {len(episodes)} 个")
    print("      - 线索: 0 个 (待添加)")

    if dry_run:
        print("\n  🔍 预览模式 - 不会实际写入文件")
        print("\n  将创建 project.json:")
        print(json.dumps(project_data, ensure_ascii=False, indent=2)[:500] + "...")
    else:
        with open(project_file, "w", encoding="utf-8") as f:
            json.dump(project_data, f, ensure_ascii=False, indent=2)
        print("\n  ✅ 已创建 project.json")

        print("  ℹ️  保留剧本中的 characters 字段以保持向后兼容")

    return True


def main():
    parser = argparse.ArgumentParser(description="迁移项目数据到 project.json")
    parser.add_argument("project", nargs="?", help="项目名称，或使用 --all 迁移所有项目")
    parser.add_argument("--all", action="store_true", help="迁移所有项目")
    parser.add_argument("--dry-run", action="store_true", help="预览模式，不实际执行")
    parser.add_argument(
        "--projects-root", "--data-root", dest="data_root", default=None, help="数据根（默认按当前配置解析）"
    )

    args = parser.parse_args()

    if not args.project and not args.all:
        parser.print_help()
        print("\n❌ 请指定项目名称或使用 --all")
        sys.exit(1)

    pm = ProjectManager(args.data_root or DataRootLayout.current().root)

    print("🚀 开始迁移...")
    print(f"   项目目录: {pm.projects_dir}")

    if args.dry_run:
        print("   📋 预览模式已启用")

    success_count = 0
    fail_count = 0

    if args.all:
        # 待迁移的旧项目还没有 project.json，不在 list_projects() 里；按项目名规则与剧本文件识别旧项目
        projects = (
            sorted(
                entry.name
                for entry in pm.projects_dir.iterdir()
                if entry.is_dir()
                and PROJECT_NAME_PATTERN.fullmatch(entry.name)
                and any((entry / "scripts").glob("*.json"))
            )
            if pm.projects_dir.is_dir()
            else []
        )
        print(f"   发现 {len(projects)} 个项目")

        for project_name in projects:
            if migrate_project(pm, project_name, dry_run=args.dry_run):
                success_count += 1
            else:
                fail_count += 1
    else:
        if migrate_project(pm, args.project, dry_run=args.dry_run):
            success_count = 1
        else:
            fail_count = 1

    print("\n" + "=" * 50)
    print("迁移完成!")
    print(f"   ✅ 成功: {success_count}")
    print(f"   ❌ 失败: {fail_count}")
    print("=" * 50)

    sys.exit(0 if fail_count == 0 else 1)


if __name__ == "__main__":
    main()
