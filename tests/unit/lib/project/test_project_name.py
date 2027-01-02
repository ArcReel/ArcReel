"""项目标识拼写规则。路由的参数绑定和错误响应由 HTTP 套件验证。"""

import pytest

from lib.project.project_manager import ProjectManager


def test_project_name_trims_surrounding_whitespace_without_changing_case():
    assert ProjectManager.normalize_project_name("  Episode-42  ") == "Episode-42"


@pytest.mark.parametrize("name", ["  ", "episode 42", "bad_name", "a/b", "剧集"])
def test_invalid_project_name_is_rejected(name):
    with pytest.raises(ValueError, match="项目标识"):
        ProjectManager.normalize_project_name(name)
