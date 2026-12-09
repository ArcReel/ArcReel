"""PROVIDER_REGISTRY 与内置三层后端注册契约测试。"""

import pytest

from lib.backends.image_backends.registry import (
    create_backend as create_image_backend,
)
from lib.backends.image_backends.registry import (
    get_registered_backends as get_image_backends,
)
from lib.backends.text_backends.registry import (
    create_backend as create_text_backend,
)
from lib.backends.text_backends.registry import (
    get_registered_backends as get_text_backends,
)
from lib.backends.video_backends.ark import SEEDANCE_BACKENDS
from lib.backends.video_backends.kling import KlingVideoBackend
from lib.backends.video_backends.registry import (
    create_backend as create_video_backend,
)
from lib.backends.video_backends.registry import (
    get_registered_backends as get_video_backends,
)
from lib.catalog import query as catalog
from lib.config.registry import PROVIDER_REGISTRY


def test_ark_and_agent_plan_registry_metadata() -> None:
    assert PROVIDER_REGISTRY["ark"].default_base_url == "https://ark.cn-beijing.volces.com/api/v3"
    assert PROVIDER_REGISTRY["gemini-aistudio"].default_base_url is None

    p = PROVIDER_REGISTRY["ark-agent-plan"]
    assert p.default_base_url == "https://ark.cn-beijing.volces.com/api/plan/v3"
    assert "api_key" in p.required_keys

    models = catalog.list_models("ark-agent-plan")
    assert {m.media_type: mid for mid, m in models.items() if m.default} == {"video": "doubao-seedance-2.0-mini"}
    baseline = {
        "doubao-seed-2.0-mini",
        "doubao-seed-2.1-lite",
        "doubao-seedream-5-0-pro",
        "doubao-seedream-5.0-flash",
        "doubao-seedance-2.5",
        "doubao-seedance-2.0",
        "doubao-seedance-2.0-fast",
        "doubao-seedance-2.0-mini",
    }
    assert baseline.issubset(set(models))
    for mid, m in models.items():
        if m.media_type == "video":
            assert m.supported_durations, f"{mid} missing supported_durations"
            assert m.resolutions, f"{mid} missing resolutions"
    fast = catalog.get_model("ark-agent-plan", "doubao-seedance-2.0-fast")
    assert fast is not None
    assert fast.resolutions == ["480p", "720p"]


def test_kling_registry_metadata_and_models() -> None:
    p = PROVIDER_REGISTRY["kling"]
    assert p.required_keys == ["api_key", "access_key", "secret_key"]
    assert p.secret_keys == ["api_key", "access_key", "secret_key"]
    assert p.credential_groups == [["api_key"], ["access_key", "secret_key"]]
    assert {"base_url", "image_max_workers", "video_max_workers"} <= set(p.optional_keys)
    assert p.default_base_url == "https://api-beijing.klingai.com/v1"
    assert {"image", "video"} <= set(catalog.provider_media_types("kling"))
    assert PROVIDER_REGISTRY["gemini-aistudio"].credential_groups == []
    assert PROVIDER_REGISTRY["dashscope"].credential_groups == []

    assert catalog.default_model("kling", "video") == "kling-v2-5-turbo"
    turbo = catalog.get_model("kling", "kling-v2-5-turbo")
    assert turbo is not None
    assert turbo.media_type == "video"
    assert turbo.supported_durations == [5, 10]
    assert turbo.resolutions
    price = catalog.provider_model_price("kling", "kling-v2-5-turbo", "video")
    assert price is not None
    assert price.price is not None

    assert catalog.default_model("kling", "image") == "kling-image-o1"
    o1 = catalog.get_model("kling", "kling-image-o1")
    assert o1 is not None
    assert o1.resolutions == ["1K", "2K"]
    assert o1.api_model_name is None
    omni = catalog.get_model("kling", "kling-v3-omni-image")
    assert omni is not None
    assert omni.api_model_name == "kling-v3-omni"
    assert omni.resolutions == ["1K", "2K", "4K"]


def test_builtin_backend_registries_and_unknown_backend_errors() -> None:
    assert "kling" in get_video_backends()
    assert isinstance(create_video_backend("kling", auth_mode="bearer", api_key="k"), KlingVideoBackend)
    assert set(SEEDANCE_BACKENDS) <= set(get_video_backends())
    for key, backend_cls in SEEDANCE_BACKENDS.items():
        assert isinstance(create_video_backend(key, api_key="k", model="m"), backend_cls)
    assert "ark-agent-plan" in get_image_backends()
    assert "openai" in get_text_backends()
    assert {"ark", "agnes", "ark-agent-plan"}.isdisjoint(set(get_text_backends()))

    with pytest.raises(ValueError, match="Unknown video backend"):
        create_video_backend("nonexistent-video-backend")
    with pytest.raises(ValueError, match="Unknown image backend"):
        create_image_backend("nonexistent-image-backend")
    with pytest.raises(ValueError, match="Unknown text backend"):
        create_text_backend("nonexistent-text-backend")
