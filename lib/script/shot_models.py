"""Grid members must resolve to a single image configuration."""

from collections.abc import Sequence

from lib.generation.spec import resolve_target_settings
from lib.infra.api_errors import BadRequestError
from lib.script.script_editor import resolve_items


class GridImageModelMismatch(BadRequestError):
    def __init__(self, key: str = "grid_image_model_mismatch", *, settings: str = "") -> None:
        self.settings = settings
        super().__init__(key)
        self.with_diagnostic({"code": self.key, "params": self.params})


def resolve_grid_spec(project: dict, script: dict, ids: Sequence[str]) -> dict:
    from lib.config.resolver import project_resolution

    items, key, _ = resolve_items(script)
    by_id = {item[key]: item for item in items}
    settings = [resolve_target_settings(project, by_id[unit]) for unit in ids]

    def config(view: dict):
        model = view.get("image_provider_i2i") or view.get("default_image_backend") or view.get("image_provider_t2i")
        provider, _, name = (model or "").partition("/")
        return model, project_resolution(view, provider, name)

    resolved = [config(view) for view in settings]
    detail = ", ".join(
        f"{unit} ({model or '–'} · {size or '–'})" for unit, (model, size) in zip(ids, resolved, strict=True)
    )
    pairs = set(resolved)
    if len({model for model, _ in pairs}) != 1:
        raise GridImageModelMismatch(settings=detail)
    if len(pairs) != 1:
        raise GridImageModelMismatch("grid_image_config_mismatch", settings=detail)
    return settings[0]
