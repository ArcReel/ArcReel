"""Skill installations live with their files, including when a project moves."""

import io
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass

import portalocker

from arcreel_market_core.market.address import source_identity
from arcreel_market_core.market.index import SkillIndexEntry
from lib.agent.skill_files import Skill, checked_path, project_skills_dir, read_folder, read_lock, valid_name
from lib.agent.skill_manager import SkillManager

from .entries import SourcedEntry
from .installations import InstallationState, version_state


@dataclass(frozen=True)
class SkillInstallation:
    installed_version: str
    state: InstallationState
    modified: bool


def skill_entries(entries: Iterable[SourcedEntry]) -> dict[tuple[str, str], SkillIndexEntry]:
    return {
        (source_identity(item.source.canonical_key), item.entry.slug): item.entry
        for item in entries
        if item.source.is_enabled and isinstance(item.entry, SkillIndexEntry)
    }


def installed_scopes(manager: SkillManager) -> dict[tuple[str, str], set[str]]:
    """Read each lock once. Only the current destination needs a full content hash."""
    scopes: dict[tuple[str, str], set[str]] = {}
    roots = {manager.global_root: "global"}
    if manager.project:
        roots[manager.root] = "project"
    for project in manager.pm.list_projects():
        try:
            path = checked_path(manager.pm.projects_dir, project)
            roots[project_skills_dir(path)] = "project"
        except ValueError:
            continue
    for root, scope in roots.items():
        try:
            for name, record in read_lock(root)["skills"].items():
                if record.get("sourceType") != "market" or name != record.get("slug") or not valid_name(name):
                    continue
                if checked_path(root, name, "SKILL.md").is_file():
                    identity = source_identity(record.get("source", "")), name
                    scopes.setdefault(identity, set()).add(scope)
        except ValueError, OSError:
            continue
    return scopes


def install_skill(manager: SkillManager, skill: Skill, confirm_overwrite: bool) -> bool:
    runtime = manager.pm.layout.runtime_dir
    runtime.mkdir(parents=True, exist_ok=True)
    with portalocker.Lock(runtime / "market-skill-install.lock", mode="a", timeout=10):
        first = (source_identity(skill.entry.get("source", "")), skill.name) not in installed_scopes(manager)
        manager.change("install", skill.scope, [skill.name], packages=[skill], confirm_overwrite=confirm_overwrite)
        return first


def skill_installations(
    manager: SkillManager, entries: Iterable[SourcedEntry]
) -> dict[tuple[str, str], SkillInstallation]:
    root = manager.root
    available = skill_entries(entries)
    installations = {}
    for name, record in read_lock(root)["skills"].items():
        if record.get("sourceType") != "market" or not valid_name(name) or name != record.get("slug"):
            continue
        folder = checked_path(root, name)
        if not folder.is_dir():
            continue
        identity = (source_identity(record.get("source", "")), name)
        version = record.get("skillVersion", "")
        skill = Skill(name, read_folder(folder), "project" if manager.project else "global", record)
        installations[identity] = SkillInstallation(
            version, version_state(version, available.get(identity)), skill.modified
        )
    return installations


def submission_zip(skill: Skill) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in sorted(skill.files.items()):
            archive.writestr(f"skills/{skill.name}/{name}", content)
    return output.getvalue()
