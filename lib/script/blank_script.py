"""为尚无正式脚本的分集建立空稿。"""

from lib.episode.episode_source_commands import episode_source_snapshot
from lib.project.project_manager import ProjectManager, find_episode
from lib.project.script_store import ScriptWriteConflict
from lib.script import formal_script
from lib.script.script_document import build_blank_script


class BlankScriptError(ValueError):
    """从空白开始被拒；``code`` 是稳定的拒绝码。

    - ``episode_not_found``：账本里没有这一集；
    - ``episode_source_conflict``：写稿依据的本集原文已更新；
    - ``formal_script_exists``：本集绑定的文件已存在，或规范路径上放着别集剧本。
    """

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


def start_blank_script(
    pm: ProjectManager, project_name: str, episode: int, *, expected_source_revision: str | None = None
) -> str:
    """在脚本锁内确认尚无正式稿，自动写稿时再在项目锁内核对原文基线。"""
    project = pm.load_project(project_name)
    if find_episode(project, episode) is None:
        raise BlankScriptError("episode_not_found", f"集（id={episode}）不在分集账本里")
    project_path = pm.get_project_path(project_name)
    try:
        filename = formal_script.formal_script_filename(project_path, project, episode)
    except formal_script.ForeignFormalScriptError as exc:
        raise BlankScriptError("formal_script_exists", str(exc)) from exc

    def check_source(current: dict) -> None:
        if episode_source_snapshot(project_path, current, episode).revision != expected_source_revision:
            raise BlankScriptError("episode_source_conflict", "本集原文已更新")

    try:
        pm.save_script(
            project_name,
            build_blank_script(project, episode),
            filename,
            expected_revision=None,
            project_update=check_source if expected_source_revision is not None else None,
        )
    except ScriptWriteConflict as exc:
        raise BlankScriptError("formal_script_exists", f"集（id={episode}）正式脚本已变更") from exc
    return filename


__all__ = ["BlankScriptError", "start_blank_script"]
