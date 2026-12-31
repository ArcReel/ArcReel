"""
清理现有项目中的冗余字段

此脚本用于迁移现有数据，移除已改为读时计算的冗余字段。
运行前请确保已备份数据。

用法:
    python scripts/migrate_clean_redundant_fields.py
    python scripts/migrate_clean_redundant_fields.py --dry-run  # 仅预览不修改
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from lib.infra.data_root_layout import DataRootLayout, list_project_dirs


def migrate_project(project_dir: Path, dry_run: bool = False) -> dict:
    """
    清理单个项目的冗余字段

    Args:
        project_dir: 项目目录路径
        dry_run: 是否仅预览不修改

    Returns:
        迁移统计信息
    """
    removed: list[str] = []
    stats = {"project_cleaned": False, "scripts_cleaned": 0, "fields_removed": removed}

    project_file = project_dir / "project.json"
    if project_file.exists():
        with open(project_file, encoding="utf-8") as f:
            project = json.load(f)

        if "status" in project:
            removed.append("project.json: status")
            project.pop("status")

        for ep in project.get("episodes", []):
            if "scenes_count" in ep:
                removed.append(f"project.json: episodes[{ep.get('episode')}].scenes_count")
                ep.pop("scenes_count")
            if "status" in ep:
                removed.append(f"project.json: episodes[{ep.get('episode')}].status")
                ep.pop("status")

        if removed:
            stats["project_cleaned"] = True
            if not dry_run:
                with open(project_file, "w", encoding="utf-8") as f:
                    json.dump(project, f, ensure_ascii=False, indent=2)

    scripts_dir = project_dir / "scripts"
    if scripts_dir.exists():
        for script_file in scripts_dir.glob("*.json"):
            with open(script_file, encoding="utf-8") as f:
                script = json.load(f)

            before = len(removed)
            script_name = script_file.name

            if "characters_in_episode" in script:
                removed.append(f"{script_name}: characters_in_episode")
                script.pop("characters_in_episode")

            if "clues_in_episode" in script:
                removed.append(f"{script_name}: clues_in_episode")
                script.pop("clues_in_episode")

            if "duration_seconds" in script:
                removed.append(f"{script_name}: duration_seconds")
                script.pop("duration_seconds")

            if "metadata" in script:
                if "total_scenes" in script["metadata"]:
                    removed.append(f"{script_name}: metadata.total_scenes")
                    script["metadata"].pop("total_scenes")
                if "estimated_duration_seconds" in script["metadata"]:
                    removed.append(f"{script_name}: metadata.estimated_duration_seconds")
                    script["metadata"].pop("estimated_duration_seconds")

            if len(removed) > before:
                stats["scripts_cleaned"] += 1
                if not dry_run:
                    with open(script_file, "w", encoding="utf-8") as f:
                        json.dump(script, f, ensure_ascii=False, indent=2)

    return stats


def main():
    parser = argparse.ArgumentParser(description="清理项目中的冗余字段")
    parser.add_argument("--dry-run", action="store_true", help="仅预览不修改")
    parser.add_argument(
        "--projects-root", "--data-root", dest="data_root", default=None, help="数据根（默认按当前配置解析）"
    )
    args = parser.parse_args()

    layout = DataRootLayout(Path(args.data_root)) if args.data_root else DataRootLayout.current()
    projects_dir = layout.projects_dir

    if not projects_dir.is_dir():
        sys.exit(f"❌ 项目目录不存在: {projects_dir}")

    if args.dry_run:
        print("🔍 预览模式 - 不会修改任何文件\n")

    total_stats = {"projects_processed": 0, "projects_cleaned": 0, "scripts_cleaned": 0, "fields_removed": []}

    for project_dir in list_project_dirs(projects_dir):
        print(f"处理项目: {project_dir.name}")
        stats = migrate_project(project_dir, args.dry_run)

        total_stats["projects_processed"] += 1
        if stats["project_cleaned"] or stats["scripts_cleaned"] > 0:
            total_stats["projects_cleaned"] += 1
        total_stats["scripts_cleaned"] += stats["scripts_cleaned"]
        total_stats["fields_removed"].extend(stats["fields_removed"])

        if stats["fields_removed"]:
            for field in stats["fields_removed"]:
                print(f"  - 移除: {field}")
        else:
            print("  - 无需清理")

    print(f"\n{'预览' if args.dry_run else '迁移'}完成:")
    print(f"  - 处理项目: {total_stats['projects_processed']}")
    print(f"  - 清理项目: {total_stats['projects_cleaned']}")
    print(f"  - 清理剧本: {total_stats['scripts_cleaned']}")
    print(f"  - 移除字段: {len(total_stats['fields_removed'])}")

    if args.dry_run and total_stats["fields_removed"]:
        print("\n要执行实际迁移，请移除 --dry-run 参数重新运行")


if __name__ == "__main__":
    main()
