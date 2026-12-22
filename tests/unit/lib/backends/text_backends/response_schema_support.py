"""文本协议响应 schema 测试。"""

from typing import get_args

from pydantic import BaseModel


class ExampleEntry(BaseModel):
    """Internal entry documentation."""

    title: str


class ExampleResponse(BaseModel):
    """Internal response documentation."""

    entries: list[ExampleEntry]


def _model_field_descriptions(model: type[BaseModel]) -> set[str]:
    """模型及其嵌套模型上全部字段的 ``description``。"""
    seen: set[type[BaseModel]] = set()
    found: set[str] = set()

    def visit(tp: object) -> None:
        if isinstance(tp, type) and issubclass(tp, BaseModel) and tp not in seen:
            seen.add(tp)
            for field in tp.model_fields.values():
                if field.description:
                    found.add(field.description)
                visit(field.annotation)
        for arg in get_args(tp):
            visit(arg)

    visit(model)
    return found


def class_docstring_texts(model: type[BaseModel]) -> set[str]:
    """``model`` 的默认 schema 里由类 docstring 生成的说明，即发给模型的内容不应带的文本。

    取顶层与各 ``$defs`` 定义上的 ``description``。与字段说明同文的除外（如 ``Composition`` 的「构图信息」）：
    默认 schema 在这种情况下只把它留在定义上，无法与字段说明区分，故从模型类上取字段说明排除掉。
    """
    raw = model.model_json_schema()
    nodes = [raw, *raw.get("$defs", {}).values()]
    return {node["description"] for node in nodes if "description" in node} - _model_field_descriptions(model)
