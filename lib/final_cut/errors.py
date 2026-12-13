"""成片渲染的领域错误：问题码稳定，HTTP、Agent 工具与队列任务各自映射。"""

from typing import Any, Literal, Self

from lib.i18n import _

type FinalCutErrorCode = Literal[
    "final_cut_narration_unavailable",
    "final_cut_presentation_unavailable",
    "final_cut_blocked",
    "final_cut_video_version_corrupted",
    "final_cut_narration_version_corrupted",
    "storyboard_export_missing",
    "storyboard_export_changed",
    "final_cut_empty",
    "final_cut_ffmpeg_unavailable",
    "final_cut_path_too_long",
    "final_cut_render_failed",
    "final_cut_acceptance_failed",
]


class FinalCutError(Exception):
    """成片无法渲染或未通过验收；``code`` 供适配器映射，``params`` 携带定位信息。"""

    def __init__(self, code: FinalCutErrorCode, message: str, **params: Any) -> None:
        super().__init__(message)
        self.code: FinalCutErrorCode = code
        self.params = params

    @classmethod
    def path_too_long(cls) -> Self:
        return cls("final_cut_path_too_long", _("final_cut_path_too_long"))


__all__ = ["FinalCutError", "FinalCutErrorCode"]
