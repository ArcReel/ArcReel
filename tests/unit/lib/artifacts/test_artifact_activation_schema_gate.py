import json
from pathlib import Path

import pytest

from lib.artifacts.artifact_activation import active_artifact_currency_resolver, register_current_resource_artifact
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION

_FUTURE = CURRENT_PROJECT_SCHEMA_VERSION + 1


@pytest.mark.parametrize(
    ("schema_version", "error"),
    [
        ("8", "schema_version must be an integer"),
        (_FUTURE, f"schema_version {_FUTURE} is newer than supported version"),
    ],
)
def test_schema_gate_rejects_invalid_versions_on_resolution_and_write(
    tmp_path: Path, schema_version: object, error: str
) -> None:
    project = {"schema_version": schema_version}
    (tmp_path / "project.json").write_text(json.dumps(project), encoding="utf-8")

    with pytest.raises(ValueError, match=error):
        active_artifact_currency_resolver(tmp_path, project)

    with pytest.raises(ValueError, match=error):
        register_current_resource_artifact(tmp_path, resource_type="characters", resource_id="hero")
