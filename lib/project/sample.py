"""Identify the bundled sample by its project metadata, independent of its name."""

from collections.abc import Mapping
from contextlib import suppress
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lib.project.project_manager import ProjectManager


def is_sample_metadata(project: Mapping[str, object]) -> bool:
    return project.get("is_onboarding_sample") is True


def is_onboarding_sample_project(manager: ProjectManager | None, name: str) -> bool:
    with suppress(Exception):
        from lib.project.project_manager import get_project_manager

        return is_sample_metadata((manager or get_project_manager()).load_project(name))
    return False
