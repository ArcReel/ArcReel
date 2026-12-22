"""Project and instance skill management, including the effective runtime view."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast
from uuid import uuid4

import portalocker

from lib.agent.agent_profile import agent_profile_dir
from lib.agent.profile_manifest import backup_project_skill, load_manifest, resolve_profile_files_for_mode
from lib.agent.skill_files import (
    SKILL_PREFIX,
    Catalog,
    Scope,
    Skill,
    SkillLockEntry,
    catalog,
    checked_path,
    file_previews,
    own_hash,
    project_skills_dir,
    read_folder,
    read_lock,
    replace_folder,
    save_lock,
    valid_name,
)
from lib.infra.api_errors import ConflictError, NotFoundError
from lib.infra.data_root_layout import list_project_dirs
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import inspect_project_schema

type Action = Literal["install", "edit", "remove", "reset", "toggle"]


def _confirm(confirmed: bool, name: str) -> None:
    if not confirmed:
        raise ConflictError("skill_confirm_overwrite", name=name).with_diagnostic({"confirm_overwrite": True})


class SkillManager:
    revision = 0

    def __init__(self, pm: ProjectManager, project_name: str | None = None):
        self.pm = pm
        self.project = pm.get_project_path(project_name) if project_name is not None else None
        self.global_root = pm.layout.global_skills_dir
        self.root = project_skills_dir(self.project) if self.project else self.global_root

    @staticmethod
    def resolve_invocable_path(
        name: str, project: Path | None, global_root: Path | None, native_roots: list[Path]
    ) -> Path | None:
        """Read the current projection and locks without synchronizing files during a turn."""
        portable = project_skills_dir(project) if project else None
        disabled = {key for root in (portable, global_root) if root for key in read_lock(root).get("disabled", [])}
        if project and (loaded := load_manifest(project)):
            record = loaded[0].skills.get(name)
            if record and f"{record['scope']}:{name}" not in disabled:
                path = project / SKILL_PREFIX / name / "SKILL.md"
                if path.is_file():
                    return path
        for scope, root in (("project", portable), ("global", global_root)):
            if root and f"{scope}:{name}" not in disabled:
                path = root / name / "SKILL.md"
                if path.is_file():
                    return path
        if any(key.endswith(f":{name}") for key in disabled):
            return None
        for root in native_roots:
            path = root / name / "SKILL.md"
            if path.is_file():
                return path
        return None

    def _catalog(self) -> Catalog:
        if self.project:
            self.pm.sync_agent_profile(self.project)
        profile = agent_profile_dir()
        mode = self.pm._resolve_content_mode(self.project) if self.project else "narration"
        return catalog(profile, resolve_profile_files_for_mode(profile, mode), self.global_root, self.project)

    def _runtime(self, sources: Catalog) -> dict[str, Skill]:
        if not self.project:
            return sources.effective()
        loaded = load_manifest(self.project)
        ledger = loaded[0].skills if loaded else {}
        root = checked_path(self.project, ".agents", "skills")
        external = read_lock(self.project)["skills"]
        result: dict[str, Skill] = {}
        if root.is_dir():
            for path in sorted(root.iterdir()):
                if not valid_name(path.name) or not path.is_dir() or path.is_symlink() or path.is_junction():
                    continue
                baseline = ledger.get(path.name, {})
                scope = cast(Scope, baseline.get("scope", "unmanaged"))
                source = sources.skills.get((scope, path.name))
                entry: SkillLockEntry = source.entry.copy() if source else external.get(path.name, {}).copy()
                if baseline:
                    entry["ownHash"] = baseline["hash"]
                result[path.name] = Skill(path.name, read_folder(path), scope, entry)
        return result

    def list(self, *, effective_only: bool = False, detail: bool = False) -> list[dict[str, Any]]:
        sources = self._catalog()
        runtime = self._runtime(sources)
        skills = sources.skills
        for skill in runtime.values():
            skills.setdefault((skill.scope, skill.name), skill)
        result = []
        for (scope, name), source in skills.items():
            actual = runtime.get(name)
            effective = actual is not None and actual.scope == scope
            if effective_only and not effective:
                continue
            skill = actual if effective and actual else source
            try:
                item = skill.describe(detail=detail)
            except ValueError:
                if effective_only:
                    continue
                item = {
                    "files": file_previews(skill.files) if detail else [],
                    "content": skill.files.get("SKILL.md", b"").decode("utf-8-sig", errors="replace"),
                    "name": name,
                    "scope": scope,
                    "description": "",
                    "user_invocable": False,
                    "modified": True,
                    "source_type": "local",
                    "has_scripts": False,
                }
            item.update(
                effective=effective,
                enabled=sources.enabled(source),
                global_disabled=f"{scope}:{name}" in sources.global_disabled,
                modified=item["modified"] or source.modified,
                projection_modified=bool(self.project and scope != "unmanaged" and effective and skill.modified),
                path=f"{SKILL_PREFIX}{name}/SKILL.md",
            )
            if source.entry.get("sourceType") == "market":
                item.update(
                    source_type="market",
                    source=source.entry.get("source"),
                    slug=source.entry.get("slug"),
                    installed_version=source.entry.get("skillVersion"),
                )
            result.append(item)
        return result

    def get(self, scope: Scope, name: str, *, visible: bool = False) -> Skill:
        sources = self._catalog()
        if visible or scope == "unmanaged":
            actual = self._runtime(sources).get(name)
            if actual and actual.scope == scope:
                return actual
        skill = sources.skills.get((scope, name))
        if not skill:
            raise NotFoundError("skill_missing", name=name)
        return skill

    def copy_skill(self, scope: Scope, name: str, *, new_name: str | None, title: str, confirm_overwrite: bool) -> None:
        skill = self.get(scope, name, visible=True)
        if new_name is None:
            if scope != "project":
                raise ValueError("Only project skills can be promoted")
            target = SkillManager(self.pm)
        else:
            if not valid_name(new_name) or new_name == name:
                raise ValueError("Invalid new skill name")
            skill = skill.with_frontmatter(name=new_name, title=title.strip(), fork=True)
            target = self
        target.change(
            "install",
            "project" if target.project else "global",
            [skill.name],
            packages=[skill],
            confirm_overwrite=confirm_overwrite,
        )

    def change(
        self,
        action: Action,
        scope: Scope,
        names: list[str],
        *,
        packages: list[Skill] | None = None,
        enabled: bool | None = None,
        confirm_overwrite: bool = False,
    ) -> None:
        if not names or not all(map(valid_name, names)) or len(names) != len(set(names)):
            raise ValueError("Invalid skill selection")
        owner = "project" if self.project else "global"
        if scope == "unmanaged" or (scope != owner and action not in {"toggle", "reset"}):
            raise ValueError("Read-only scope")
        if action == "reset" and not self.project:
            raise ValueError("No project")
        if action == "toggle" and enabled is None:
            raise ValueError("Missing enabled state")
        runtime = self.pm.layout.runtime_dir
        runtime.mkdir(parents=True, exist_ok=True)
        with portalocker.Lock(runtime / "skill-management.lock", mode="a", timeout=10):
            sources = self._catalog()
            lock = read_lock(self.root)
            disabled = set(lock.get("disabled", []))
            updates = {skill.name: skill for skill in packages or []}
            if action in {"install", "edit"} and set(names) != updates.keys():
                raise ValueError("Invalid skill selection")
            for name in names:
                existing = sources.skills.get((scope, name))
                if not existing and action != "install":
                    raise NotFoundError("skill_missing", name=name)
                if action in {"install", "edit", "remove"}:
                    target = checked_path(self.root, name)
                    if target.exists() and not target.is_dir():
                        raise ValueError("Skill path is not a directory")
                    if target.exists() and (action == "install" or not existing or existing.modified):
                        _confirm(confirm_overwrite, name)
                    if action != "remove":
                        incoming = updates[name]
                        incoming.metadata()
                        if action == "edit" and existing:
                            incoming = Skill(name, {**existing.files, **incoming.files}, scope, existing.entry)
                            updates[name] = incoming
                key = f"{scope}:{name}"
                if action == "toggle" and not enabled:
                    disabled.add(key)
                elif action != "edit":
                    disabled.discard(key)

            projects = (
                [self.project]
                if self.project
                else [
                    path
                    for path in list_project_dirs(self.pm.projects_dir)
                    if not path.is_symlink() and inspect_project_schema(path).state == "supported"
                ]
            )
            resets: dict[Path, set[str]] = {}
            for project in projects:
                loaded = load_manifest(project)
                if not loaded:
                    continue
                for name in names:
                    record = loaded[0].skills.get(name)
                    if not record:
                        continue
                    if record["scope"] != scope:
                        priorities = ("builtin", "global", "project")
                        activating = action == "install" or (action == "toggle" and enabled)
                        if not activating or priorities.index(scope) < priorities.index(record["scope"]):
                            continue
                        if not self.project and f"{scope}:{name}" in read_lock(project_skills_dir(project)).get(
                            "disabled", []
                        ):
                            continue
                    path = checked_path(project, ".agents", "skills", name)
                    if not path.exists() or own_hash(read_folder(path)) != record["hash"]:
                        _confirm(confirm_overwrite, name)
                        resets.setdefault(project, set()).add(name)

            if action in {"install", "edit", "remove"}:
                for name in names:
                    target = checked_path(self.root, name)
                    if target.exists():
                        if self.project:
                            backup_project_skill(self.project, target)
                        else:
                            trash = checked_path(self.root, ".trash", uuid4().hex)
                            trash.mkdir(parents=True)
                            replace_folder(trash / name, read_folder(target))
                    if action == "remove":
                        replace_folder(target, {})
                        lock["skills"].pop(name, None)
                        continue
                    skill = updates[name]
                    replace_folder(target, skill.files)
                    now = datetime.now(UTC).isoformat()
                    entry = skill.entry.copy()
                    entry.setdefault("installedAt", now)
                    entry.setdefault("source", name)
                    entry.setdefault("sourceType", "local")
                    if action != "edit" or entry.get("sourceType") == "local":
                        entry.update(computedHash=skill.digest, ownHash=skill.digest)
                    entry["updatedAt"] = now
                    lock["skills"][name] = entry
            if action != "reset":
                lock["disabled"] = sorted(disabled)
                save_lock(self.root, lock)
            for project in projects:
                self.pm.sync_agent_profile(project, reset_skills=resets.get(project))
            SkillManager.revision += 1
