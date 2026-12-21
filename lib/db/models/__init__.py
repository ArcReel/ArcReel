"""ORM model exports."""

from lib.db.models.agent import Agent
from lib.db.models.agent_memory_search import AgentMemorySearchDoc
from lib.db.models.api_call import ApiCall
from lib.db.models.api_key import ApiKey
from lib.db.models.asset import Asset, AssetDerivative
from lib.db.models.asset_library import AssetLibraryAccount, AssetLibraryBinding, ProviderAssetLink
from lib.db.models.builtin_provider_model import BuiltinProviderModelState
from lib.db.models.catalog_official_sync import CatalogOfficialSync
from lib.db.models.catalog_user_entry import CatalogUserEntry
from lib.db.models.config import ProviderConfig, SystemSetting
from lib.db.models.credential import ProviderCredential
from lib.db.models.custom_endpoint import CustomEndpoint
from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from lib.db.models.external_image_lease import ExternalImageLease
from lib.db.models.market_installation import MarketInstallation
from lib.db.models.market_source import MarketSource
from lib.db.models.market_submission import MarketSubmission
from lib.db.models.material import GlobalMaterial
from lib.db.models.mcp_server import McpServer
from lib.db.models.object_storage import FormalObject, FormalObjectRef, ObjectStorageConnection, RelayObject
from lib.db.models.session import AgentSession
from lib.db.models.session_event import AgentSessionEventLogEntry
from lib.db.models.session_message_link import AgentSessionUserMessageLink
from lib.db.models.task import BatchTask, GenerationBatch, Task, WorkerLease
from lib.db.models.user import User
from lib.db.models.wakeup_delivery import AgentWakeupDelivery

__all__ = [
    "Agent",
    "AgentMemorySearchDoc",
    "AgentSession",
    "AgentSessionEventLogEntry",
    "AgentSessionUserMessageLink",
    "AgentWakeupDelivery",
    "ApiCall",
    "ApiKey",
    "Asset",
    "AssetDerivative",
    "AssetLibraryAccount",
    "AssetLibraryBinding",
    "BatchTask",
    "BuiltinProviderModelState",
    "CatalogOfficialSync",
    "CatalogUserEntry",
    "CustomEndpoint",
    "CustomProvider",
    "CustomProviderModel",
    "ExternalImageLease",
    "FormalObject",
    "FormalObjectRef",
    "GenerationBatch",
    "GlobalMaterial",
    "MarketInstallation",
    "MarketSource",
    "MarketSubmission",
    "McpServer",
    "ObjectStorageConnection",
    "ProviderAssetLink",
    "ProviderConfig",
    "ProviderCredential",
    "RelayObject",
    "SystemSetting",
    "Task",
    "User",
    "WorkerLease",
    "register_models",
]


def register_models() -> None:
    """把本包内全部 ORM 模型登记到 ``Base.metadata``。

    登记发生在 import 本模块时（模型类定义即注册），本函数不做额外工作；
    调用它是为了让「因副作用而 import」在调用点显式可见。
    """
