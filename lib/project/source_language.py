"""概述与分集规划共用的项目语言设置。"""

from collections.abc import Mapping


def project_source_language(project: Mapping[str, object]) -> str | None:
    """未设置语言时留给文本模型按源文判断。"""
    value = project.get("source_language")
    if isinstance(value, str):
        return value.strip() or None
    return None
