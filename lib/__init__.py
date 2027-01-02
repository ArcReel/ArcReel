from typing import TYPE_CHECKING

from lib.infra.env_init import PROJECT_ROOT

if TYPE_CHECKING:
    from lib.infra.validation_messages import ValidationResult
    from lib.project.data_validator import DataValidator, validate_episode, validate_project
    from lib.project.project_manager import ProjectManager

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "DataValidator": ("lib.project.data_validator", "DataValidator"),
    "ProjectManager": ("lib.project.project_manager", "ProjectManager"),
    "ValidationResult": ("lib.infra.validation_messages", "ValidationResult"),
    "validate_episode": ("lib.project.data_validator", "validate_episode"),
    "validate_project": ("lib.project.data_validator", "validate_project"),
}


def __getattr__(name: str) -> object:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    module_name, attr_name = target
    value = getattr(import_module(module_name), attr_name)
    globals()[name] = value
    return value


__all__ = [
    "PROJECT_ROOT",
    "DataValidator",
    "ProjectManager",
    "ValidationResult",
    "validate_episode",
    "validate_project",
]
