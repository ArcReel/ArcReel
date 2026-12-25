import json

from lib.project.project_manager import ProjectManager
from scripts.migrate_clean_redundant_fields import migrate_project as clean
from scripts.migrate_to_project_json import migrate_project


def test_cleanup_preview_matches_real_counts_without_writes(tmp_path):
    project = tmp_path / "project.json"
    project.write_text('{"episodes":[{"status":"done"}]}', encoding="utf-8")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    script = scripts / "episode1.json"
    script.write_text('{"metadata":{"total_scenes":1}}', encoding="utf-8")
    (scripts / "episode2.json").write_text("{}", encoding="utf-8")
    original = project.read_bytes(), script.read_bytes()

    preview = clean(tmp_path, dry_run=True)
    assert (project.read_bytes(), script.read_bytes()) == original
    assert preview == clean(tmp_path)
    assert preview["project_cleaned"]
    assert preview["scripts_cleaned"] == 1


def test_migration_preserves_distinct_numbered_scripts(tmp_path):
    pm = ProjectManager(tmp_path)
    root = pm.projects_dir / "legacy"
    (root / "scripts").mkdir(parents=True)
    names = ["episode1", "episode_2", "part_03_text", "episode10", "chapter11", "chapter_12"]
    for name in names:
        (root / "scripts" / f"{name}.json").write_text("{}", encoding="utf-8")
    assert migrate_project(pm, "legacy")
    episodes = json.loads((root / "project.json").read_text(encoding="utf-8"))["episodes"]
    assert [item["episode"] for item in episodes] == [1, 2, 3, 10, 11, 12]
