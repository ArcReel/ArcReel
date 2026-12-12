"""项目概述的文本生成提示词。"""

from lib.prompts.prompt_templates.builtin import builtin_templates


def build_overview_prompt(source_content: str, source_kind: str = "novel", target_language: str | None = None) -> str:
    """构建项目概述（overview）生成 prompt，措辞在内置模版 ``text/source_overview``。

    ``source_kind`` 非 ``"screenplay"`` 的取值（含缺省与非法值）一律按 ``"novel"`` 渲染。未指定目标语言时，概述随源文语言。
    """
    return builtin_templates.render(
        "text/source_overview",
        source_kind="screenplay" if source_kind == "screenplay" else "novel",
        target_language=target_language,
        source_content=source_content,
    )
