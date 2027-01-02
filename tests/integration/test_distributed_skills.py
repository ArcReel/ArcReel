import json
import shutil
import subprocess
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = REPO_ROOT / "skills"
EMBEDDED_SKILLS_ROOT = REPO_ROOT / "agent_runtime_profile" / ".agents" / "skills"


def _skill_dirs(root: Path) -> dict[str, Path]:
    return {path.name: path for path in sorted(root.iterdir()) if (path / "SKILL.md").is_file()}


def test_release_replaces_the_public_skill_catalog(tmp_path: Path) -> None:
    source = tmp_path / "source"
    for root in (SKILLS_ROOT, EMBEDDED_SKILLS_ROOT):
        shutil.copytree(root, source / root.relative_to(REPO_ROOT))
    mirror = tmp_path / "distribution"
    for name in ("video-workflow", "manage-project", "old-skill"):
        legacy = mirror / "skills" / name
        legacy.mkdir(parents=True)
        (legacy / "SKILL.md").write_text("obsolete")

    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/sync-public-skills.yml").read_text())
    step = next(step for step in workflow["jobs"]["sync"]["steps"] if step.get("name") == "Mirror skills")
    subprocess.run(["bash", "-ec", step["run"]], cwd=tmp_path, check=True)

    for path in ("README.md", "LICENSE", ".claude-plugin/plugin.json"):
        assert (mirror / path).read_bytes() == (SKILLS_ROOT / path).read_bytes()
    manifest = json.loads((mirror / ".claude-plugin/plugin.json").read_text())
    skills = _skill_dirs(EMBEDDED_SKILLS_ROOT) | _skill_dirs(SKILLS_ROOT)
    assert sorted(manifest["skills"]) == sorted(f"./skills/{name}" for name in skills)
    assert {path.name for path in (mirror / "skills").iterdir()} == skills.keys()
    readme = (mirror / "README.md").read_text()
    for name, root in skills.items():
        assert f"`{name}`" in readme
        assert (mirror / "skills" / name / "SKILL.md").read_bytes() == (root / "SKILL.md").read_bytes()
