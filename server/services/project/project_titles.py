"""按项目名批量读取项目标题。"""

from collections.abc import Iterable

from lib.project.project_manager import ProjectManager


def project_titles(projects: ProjectManager, project_names: Iterable[str | None]) -> dict[str, str]:
    """项目名 → 标题，只含读得到且标题非空的项目。

    已删除、读取失败或未设标题的项目不进映射，由界面回退显示项目名或标明无法定位。
    """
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
    return titles
