"""从全局资产库应用到项目的用例共享的库资产构造与资产图时效读取。"""

from fastapi.testclient import TestClient

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactStatus
from lib.project.asset_derivatives import derivative_artifact_key, derivative_sheet_relative_path
from lib.project.asset_types import DERIVATIVES_FIELD
from lib.project.project_manager import ProjectManager
from tests.integration.server.derivative_sheet_support import solid_png_bytes

_OWNER = "王"
_DERIVATIVES = (("战斗装", "黑甲", (120, 0, 0)), ("便装", "布衣", (0, 120, 0)))

LIBRARY_SHEETS_ALL_CURRENT = dict.fromkeys(
    (_OWNER, *(name for name, _desc, _color in _DERIVATIVES)), ArtifactStatus.CURRENT
)


def store_character_with_derivatives(client: TestClient, pm: ProjectManager, *, owner_description: str) -> str:
    """在源项目 source 里造一个带资产图和两个衍生资产图的角色「王」，经 ``/assets/from-project`` 存入资产库，返回库资产 id。"""

    asset = store_character_sheets(
        client,
        pm,
        owner_description=owner_description,
        owner_sheet=solid_png_bytes((30, 30, 30)),
        derivatives={name: (description, solid_png_bytes(color)) for name, description, color in _DERIVATIVES},
    )
    return asset["id"]


def store_character_sheets(
    client: TestClient,
    pm: ProjectManager,
    *,
    derivatives: dict[str, tuple[str, bytes]],
    owner: str = _OWNER,
    owner_description: str = "白衣少年",
    owner_sheet: bytes | None = None,
    voice_style: str = "",
) -> dict:
    """按原始登记顺序写入衍生图，连同可选的本体图一起入库。"""
    pm.create_project("source")
    pm.create_project_metadata("source", "Source", "Anime", "narration")
    pm.add_character("source", owner, owner_description, voice_style)
    if owner_sheet is not None:
        pm.install_asset_sheet_bytes("character", "source", owner, f"characters/{owner}.png", owner_sheet)
    source_dir = pm.get_project_path("source")
    table = {}
    for name, (description, content) in derivatives.items():
        relative = derivative_sheet_relative_path("character", owner, name)
        path = source_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        table[name] = {"description": description, "character_sheet": relative}
    pm.update_asset_entry("character", "source", owner, lambda entry: entry.__setitem__(DERIVATIVES_FIELD, table))
    return store_project_character(client, "source", owner)


def store_project_character(client: TestClient, project: str, owner: str, *, overwrite: bool = False) -> dict:
    payload = {"project_name": project, "resource_type": "character", "resource_id": owner}
    response = client.post("/api/v1/assets/from-project", json=payload | ({"overwrite": True} if overwrite else {}))
    assert response.status_code == 200, response.text
    return response.json()["asset"]


def character_sheet_statuses(pm: ProjectManager, project_name: str, owner: str) -> dict[str, ArtifactStatus]:
    """角色资产图（键为角色名）与它每个衍生资产图（键为衍生名）当前的时效。"""

    project_dir = pm.get_project_path(project_name)
    resolver = ArtifactCurrencyResolver(project_dir)
    entry = pm.load_project(project_name)["characters"][owner]
    statuses = {
        owner: resolver.compare(
            ArtifactKey.asset_sheet("character", owner), artifact_path=entry["character_sheet"]
        ).status
    }
    for derivative_name, derivative in entry[DERIVATIVES_FIELD].items():
        statuses[derivative_name] = resolver.compare(
            derivative_artifact_key("character", owner, derivative_name), artifact_path=derivative["character_sheet"]
        ).status
    return statuses
