"""正式脚本的文件归属与内容修订。"""

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from lib.episode.episode_paths import episode_script_filename
from lib.infra.json_io import load_json_or_none
from lib.infra.path_safety import try_safe_join
from lib.project.project_manager import ProjectManager, find_episode


def _bound_script_filename(project: Mapping[str, Any], episode: int) -> str | None:
    """该集 project.json 绑定的剧本文件名（归一到 ``scripts/`` 下的名字）；未绑定时 None。"""

    entry = find_episode(project, episode)
    binding = entry.get("script_file") if isinstance(entry, dict) else None
    if not isinstance(binding, str) or not binding:
        return None
    return ProjectManager.normalize_script_filename(binding) or None


class ForeignFormalScriptError(ValueError):
    """该集没有可读写的正式脚本位置：绑定不在盘上，而规范路径上那份文件不是本集剧本。

    携带集 ID 与占位的文件名，供调用方给出可定位的提示。继承 ``ValueError`` 让尚未单独处置这一形态
    的调用点也按「拒绝」而不是按「成功」收场。
    """

    def __init__(self, episode: int, filename: str) -> None:
        super().__init__(
            f"集（id={episode}）的规范剧本路径 scripts/{filename} 上是另一集的剧本，不能当作本集正式脚本读写"
        )
        self.episode = episode
        self.filename = filename


def formal_script_filename(project_path: Path, project: Mapping[str, Any], episode: int) -> str:
    """该集正式脚本在 ``scripts/`` 下的文件名。

    project.json 绑定的 ``script_file`` 指向盘上文件时取绑定；绑定缺失、越界或文件不存在时回落规范
    文件名 ``episode_N.json``。

    回落只在规范路径空着、或那上面确是本集剧本时成立：迁移跳过的集绑着已消失的旧路径，而规范路径
    上放着别集剧本，无条件回落会让读拿到别集内容、让写整份重建别集的在世剧本并把本集绑上去。这一
    形态抛 ``ForeignFormalScriptError``；归属判据（读不成对象或内部集号不符）与 v14→v15 改名前的
    那次校验一致。
    """
    filename = _bound_script_filename(project, episode)
    if filename is not None:
        path = try_safe_join(project_path / "scripts", filename)
        if path is not None and path.is_file():
            return filename
    canonical = episode_script_filename(episode)
    canonical_path = project_path / "scripts" / canonical
    if canonical_path.is_file():
        script = load_json_or_none(canonical_path)
        recorded = script.get("episode") if isinstance(script, dict) else None
        if type(recorded) is not int or recorded != episode:
            raise ForeignFormalScriptError(episode, canonical)
    return canonical
