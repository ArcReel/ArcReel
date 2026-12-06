"""按项目名批量读取项目标题。"""

from collections.abc import Iterable

from lib.project.project_manager import ProjectManager


def project_titles(
    projects: ProjectManager, project_names: Iterable[str | None], *, fallback_to_name: bool = False
) -> dict[str, str]:
    """读取可访问项目的标题。启用 fallback_to_name 时，无标题项目使用项目名。"""
    titles: dict[str, str] = {}
    for name in set(project_names):
        if not name:
            continue
        try:
            title = projects.load_project(name).get("title")
        except (OSError, ValueError):
            continue
        if isinstance(title, str) and title.strip():
            titles[name] = title.strip()
        elif fallback_to_name:
            titles[name] = name
    return titles
