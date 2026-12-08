"""目录查询：按供应商取模型、列模型、取默认模型与价格的读契约。"""

import pytest

from arcreel_catalog_core import parse_catalog, parse_entry
from lib.catalog import query as catalog
from lib.catalog.errors import ModelNotInCatalogError
from lib.catalog.query import CatalogModel
from tests.catalog_support import install_catalog


def _entry(name: str, media_type: str, facts: dict, **extra) -> dict:
    return {
        "maker": "acme",
        "name": name,
        "media_type": media_type,
        "display_name": name.title(),
        "facts": facts,
        **extra,
    }


_CATALOG = {
    "dataset_version": "2026-01-01T00:00:00Z",
    "entries": [
        _entry("chat", "text", {"image_input": True, "max_output_tokens": 8192}),
        _entry("img-old", "image", {"text_to_image": True}, discontinued=True),
        _entry("img-new", "image", {"text_to_image": True, "image_to_image": True, "resolutions": ["1K", "2K"]}),
        _entry(
            "omni",
            "video",
            {"durations": [5, 10], "resolutions": ["720p"], "duration_constraints": {"with_reference_images": [5]}},
        ),
        _entry("omni", "image", {"image_to_image": True}),
        _entry("tts", "audio", {}),
    ],
    "builtin_providers": {
        "acme": {
            "models": [
                {"api_model_name": "chat", "entry": "acme/chat"},
                {"api_model_name": "img-old", "entry": "acme/img-old"},
                {"api_model_name": "img-new", "entry": "acme/img-new"},
                {"api_model_name": "ghost", "entry": "acme/ghost"},
                {"api_model_name": "tts", "entry": "acme/tts"},
            ],
            "defaults": {"image": "img-new"},
        },
        "kling": {
            "models": [
                {"api_model_name": "omni", "entry": "acme/omni", "media_type": "video"},
                {"api_model_name": "kling-v3-omni", "entry": "acme/omni", "media_type": "image"},
            ],
            "defaults": {"image": "kling-v3-omni"},
        },
    },
}


@pytest.mark.parametrize(("fields", "expected"), [({}, None), ({"agent_protocols": []}, [])])
def test_text_model_preserves_undeclared_and_explicit_empty_protocols(monkeypatch, fields, expected):
    model = {"api_model_name": "chat", "entry": "acme/chat", **fields}
    install_catalog(monkeypatch, parse_catalog({**_CATALOG, "builtin_providers": {"acme": {"models": [model]}}}))
    assert catalog.list_models("acme")["chat"].agent_protocols == expected


@pytest.fixture
def acme_catalog(monkeypatch):
    install_catalog(monkeypatch, parse_catalog(_CATALOG))


@pytest.mark.usefixtures("acme_catalog")
class TestCatalogQuery:
    def test_get_model_reads_entry_facts_and_none_when_unknown(self):
        assert catalog.get_model("acme", "img-new") == CatalogModel(
            display_name="Img-New",
            agent_protocols=[],
            media_type="image",
            capabilities=["text_to_image", "image_to_image"],
            default=True,
            resolutions=["1K", "2K"],
        )
        assert catalog.get_model("acme", "missing") is None
        assert catalog.get_model("unknown-provider", "img-new") is None

    def test_capabilities_follow_entry_facts_per_media_type(self):
        chat = catalog.get_model("acme", "chat")
        tts = catalog.get_model("acme", "tts")

        assert chat is not None
        assert (chat.capabilities, chat.max_output_tokens) == (["text_generation", "vision"], 8192)
        assert tts is not None
        assert tts.capabilities == ["text_to_speech"]

    def test_list_models_keeps_listing_order_and_hides_discontinued_entries(self):
        models = catalog.list_models("acme")

        assert list(models) == ["chat", "img-old", "img-new", "tts"]
        assert [mid for mid, m in models.items() if m.hidden] == ["img-old"]
        assert catalog.list_models("unknown-provider") == {}

    def test_amphibious_image_model_keeps_its_legacy_key(self):
        models = catalog.list_models("kling")

        assert list(models) == ["omni", "kling-v3-omni-image"]
        image = models["kling-v3-omni-image"]
        assert (image.media_type, image.api_model_name, image.default) == ("image", "kling-v3-omni", True)
        video = models["omni"]
        assert (video.api_model_name, video.supported_durations, video.reference_image_durations) == (
            None,
            [5, 10],
            [5],
        )

    def test_default_model_is_per_media_type(self):
        assert catalog.default_model("acme", "image") == "img-new"
        assert catalog.default_model("acme", "text") is None
        assert catalog.default_model("kling", "image") == "kling-v3-omni-image"
        assert catalog.default_model("unknown-provider", "image") is None

    def test_provider_aggregates_cover_all_models(self):
        assert catalog.provider_media_types("acme") == ["audio", "image", "text"]
        assert catalog.provider_capabilities("acme") == [
            "image_to_image",
            "text_generation",
            "text_to_image",
            "text_to_speech",
            "vision",
        ]
        assert catalog.provider_media_types("unknown-provider") == []


def _with_listing_models(*extra: dict, defaults: dict | None = None) -> dict:
    raw = {**_CATALOG, "entries": [*_CATALOG["entries"], _entry("next", "text", {})]}
    acme = raw["builtin_providers"]["acme"]
    raw["builtin_providers"] = {
        **raw["builtin_providers"],
        "acme": {"models": [*acme["models"], *extra], "defaults": {**acme["defaults"], **(defaults or {})}},
    }
    return raw


def test_min_app_version_unmet_keeps_model_out_of_listing_and_default(monkeypatch):
    raw = _with_listing_models(
        {"api_model_name": "next", "entry": "acme/next", "min_app_version": "999.0.0"},
        defaults={"text": "next"},
    )
    install_catalog(monkeypatch, parse_catalog(raw))

    assert catalog.get_model("acme", "next") is None
    assert "next" not in catalog.list_models("acme")
    assert "next" not in {view.model_id for view in catalog.provider_models("acme")}
    assert catalog.default_model("acme", "text") is None
    with pytest.raises(ModelNotInCatalogError):
        catalog.require_callable("acme", "next", "text")
    [gated] = catalog.version_gated_models("acme")
    assert (gated.model_id, gated.official, gated.model.default) == ("next", True, False)
    assert (gated.min_app_version, gated.min_app_version_satisfied) == ("999.0.0", False)
    assert catalog.version_gated_models("unknown-provider") == []


def test_user_added_model_takes_over_version_gated_official_key(monkeypatch, request):
    raw = _with_listing_models({"api_model_name": "next", "entry": "acme/next", "min_app_version": "999.0.0"})
    install_catalog(monkeypatch, parse_catalog(raw))
    catalog.install_user_added_models([catalog.UserAddedModel("acme", "next", "text")])
    request.addfinalizer(lambda: catalog.install_user_added_models(()))

    view = next(view for view in catalog.provider_models("acme") if view.model_id == "next")
    assert (view.official, view.min_app_version, view.min_app_version_satisfied) == (False, None, True)
    assert catalog.version_gated_models("acme") == []


def test_min_app_version_met_keeps_model(monkeypatch):
    raw = _with_listing_models(
        {"api_model_name": "next", "entry": "acme/next", "min_app_version": "0.1.0"},
        defaults={"text": "next"},
    )
    install_catalog(monkeypatch, parse_catalog(raw))

    assert catalog.get_model("acme", "next") is not None
    assert catalog.default_model("acme", "text") == "next"
    view = next(view for view in catalog.provider_models("acme") if view.model_id == "next")
    assert (view.min_app_version, view.min_app_version_satisfied) == ("0.1.0", True)
    assert catalog.version_gated_models("acme") == []


@pytest.fixture
def user_added_models(acme_catalog):
    catalog.install_user_added_models(
        [
            catalog.UserAddedModel("acme", "chat-pro", "text", multiplier=0.5),
            catalog.UserAddedModel("acme", "vendor/chat", "text", multiplier=2.0),
            catalog.UserAddedModel("acme", "clip-x", "video", fallback_durations=(4, 8)),
            catalog.UserAddedModel("acme", "img-new", "image", multiplier=3.0),
        ]
    )
    yield
    catalog.install_user_added_models(())


@pytest.mark.usefixtures("user_added_models")
class TestUserAddedModels:
    def test_unmatched_model_is_resolvable_and_unpriced(self):
        assert catalog.get_model("acme", "chat-pro") == CatalogModel(
            display_name="chat-pro", media_type="text", capabilities=["text_generation"]
        )
        assert catalog.provider_model_price("acme", "chat-pro", "text") == catalog.ModelPrice(
            price=None, multiplier=0.5, entry_found=False
        )
        video = catalog.get_model("acme", "clip-x", media_type="video")
        assert video is not None
        assert video.supported_durations == [4, 8]

    def test_name_matched_model_takes_entry_facts_and_own_multiplier(self):
        model = catalog.get_model("acme", "vendor/chat")
        assert model is not None
        assert (model.display_name, model.max_output_tokens) == ("Chat", 8192)
        price = catalog.provider_model_price("acme", "vendor/chat", "text")
        assert price is not None
        assert (price.multiplier, price.entry_found) == (2.0, True)

    def test_official_listing_wins_over_same_key(self):
        views = catalog.provider_models("acme")
        assert [(v.model_id, v.official) for v in views if v.model_id == "img-new"] == [("img-new", True)]
        assert [v.model_id for v in views if not v.official] == ["chat-pro", "vendor/chat", "clip-x"]
        price = catalog.provider_model_price("acme", "img-new", "image")
        assert price is not None
        assert price.multiplier == 1.0


def _user_copy(name: str, media_type: str, facts: dict, **extra):
    return parse_entry(_entry(name, media_type, facts, **extra))


@pytest.fixture
def user_entries(acme_catalog):
    catalog.install_user_entries(
        [
            _user_copy("chat", "text", {"max_output_tokens": 1024}, display_name="My Chat"),
            _user_copy("homebrew", "text", {"structured_output": True}),
        ]
    )
    yield
    catalog.install_user_entries(())


@pytest.mark.usefixtures("user_entries")
class TestUserEntries:
    def test_user_copy_replaces_entry_for_every_provider_model_using_it(self):
        model = catalog.get_model("acme", "chat")

        assert model is not None
        assert (model.display_name, model.capabilities, model.max_output_tokens) == (
            "My Chat",
            ["text_generation"],
            1024,
        )
        found = catalog.find_entry("chat", media_type="text")
        assert found is not None
        assert found.display_name == "My Chat"

    def test_entry_source_and_official_entry(self):
        chat = catalog.find_entry("chat", media_type="text")
        homebrew = catalog.find_entry("homebrew", media_type="text")
        img = catalog.find_entry("img-new", media_type="image")
        assert chat is not None
        assert homebrew is not None
        assert img is not None

        assert catalog.entry_source(chat.key) == "modified"
        official = catalog.official_entry(chat.key)
        assert official is not None
        assert official.display_name == "Chat"
        assert catalog.entry_source(homebrew.key) == "user_created"
        assert catalog.official_entry(homebrew.key) is None
        assert catalog.entry_source(img.key) == "official"

    def test_user_created_entry_is_searchable(self):
        hits = catalog.search_entries("homebrew")

        assert [(hit.name, hit.display_name) for hit in hits] == [("homebrew", "Homebrew")]

    def test_discarding_copies_returns_to_official_data(self):
        catalog.install_user_entries(())

        model = catalog.get_model("acme", "chat")
        assert model is not None
        assert (model.display_name, model.max_output_tokens) == ("Chat", 8192)


def test_user_copy_price_table_is_used_for_pricing(acme_catalog):
    price = {
        "currency": "CNY",
        "meters": [{"meter": "output_images", "dims": [], "rows": [{"when": {}, "price": 0.3}]}],
    }
    catalog.install_user_entries(
        [_user_copy("img-new", "image", {"text_to_image": True, "resolutions": ["1K"]}, price=price)]
    )
    try:
        priced = catalog.provider_model_price("acme", "img-new", "image")
        assert priced is not None
        assert priced.price is not None
        assert (priced.price.currency, priced.price.meters[0].rows[0].price) == ("CNY", 0.3)
        model = catalog.get_model("acme", "img-new")
        assert model is not None
        assert (model.capabilities, model.resolutions) == (["text_to_image"], ["1K"])
    finally:
        catalog.install_user_entries(())


@pytest.mark.parametrize("api_name", ["kling-v3", "kling-v3-omni", "kling-4.0"])
@pytest.mark.parametrize("image_first", [False, True])
def test_kling_amphibious_models_are_readable_in_both_media(monkeypatch, api_name, image_first):
    models = [
        {"api_model_name": api_name, "entry": "acme/omni", "media_type": media}
        for media in (["image", "video"] if image_first else ["video", "image"])
    ]
    raw = {**_CATALOG, "builtin_providers": {"kling": {"models": models, "defaults": {"image": api_name}}}}
    install_catalog(monkeypatch, parse_catalog(raw))

    assert set(catalog.list_models("kling")) == {api_name, f"{api_name}-image"}
    video = catalog.get_model("kling", api_name, media_type="video")
    image = catalog.get_model("kling", f"{api_name}-image", media_type="image")
    assert video is not None
    assert video.media_type == "video"
    assert image is not None
    assert (image.media_type, image.api_model_name, image.default) == ("image", api_name, True)
    assert catalog.default_model("kling", "image") == f"{api_name}-image"


def test_provider_model_view_price_narrows_with_resolutions(monkeypatch):
    from arcreel_catalog_core import (
        BuiltinProviderListing,
        BuiltinProviderModel,
        CatalogData,
        CatalogEntry,
        Meter,
        PriceRow,
        PriceTable,
        VideoFacts,
    )

    full_price = PriceTable(
        currency="CNY",
        meters=(
            Meter(
                meter="video_tokens",
                dims=("resolution", "input_video"),
                rows=(
                    PriceRow(when={"resolution": "720p", "input_video": False}, price=70.0),
                    PriceRow(when={"resolution": "720p", "input_video": True}, price=42.0),
                    PriceRow(when={"resolution": "1080p", "input_video": False}, price=77.0),
                    PriceRow(when={"resolution": "4k", "input_video": True}, price=19.0),
                ),
                defaults={"resolution": "720p", "input_video": False},
            ),
        ),
    )
    only_4k_price = PriceTable(
        currency="CNY",
        meters=(
            Meter(
                meter="video_tokens",
                dims=("resolution",),
                rows=(PriceRow(when={"resolution": "4k"}, price=31.0),),
                defaults={"resolution": "4k"},
            ),
        ),
    )
    shared_entry = CatalogEntry(
        maker="acme",
        name="clip-pro",
        media_type="video",
        display_name="Clip Pro",
        facts=VideoFacts(durations=(5, 10), resolutions=("720p", "1080p", "4k")),
        price=full_price,
    )
    only_4k_entry = CatalogEntry(
        maker="acme",
        name="clip-4k",
        media_type="video",
        display_name="Clip 4K",
        facts=VideoFacts(durations=(5,), resolutions=("720p", "4k")),
        price=only_4k_price,
    )
    data = CatalogData(
        dataset_version="2026-11-28T00:00:00Z",
        entries=(shared_entry, only_4k_entry),
        builtin_providers={
            "acme": BuiltinProviderListing(
                models=(
                    BuiltinProviderModel(api_model_name="clip-full", entry="acme/clip-pro"),
                    BuiltinProviderModel(
                        api_model_name="clip-narrowed",
                        entry="acme/clip-pro",
                        resolutions=("720p", "1080p"),
                    ),
                    BuiltinProviderModel(
                        api_model_name="clip-empty",
                        entry="acme/clip-4k",
                        resolutions=("720p",),
                    ),
                    BuiltinProviderModel(
                        api_model_name="clip-gated",
                        entry="acme/clip-pro",
                        resolutions=("720p",),
                        min_app_version="999.0.0",
                    ),
                ),
                defaults={"video": "clip-full"},
            ),
        },
    )
    install_catalog(monkeypatch, data)

    views = {view.model_id: view for view in catalog.provider_models("acme")}
    assert views["clip-full"].price == full_price
    assert views["clip-full"].entry == shared_entry

    narrowed = views["clip-narrowed"]
    narrowed_price = catalog.provider_model_price("acme", "clip-narrowed", "video")
    assert narrowed_price is not None
    assert narrowed.price == narrowed_price.price
    assert narrowed.price is not None
    assert [row.price for row in narrowed.price.meters[0].rows] == [70.0, 42.0, 77.0]
    assert narrowed.entry == shared_entry

    empty = views["clip-empty"]
    empty_price = catalog.provider_model_price("acme", "clip-empty", "video")
    assert empty_price is not None
    assert empty.price == empty_price.price
    assert empty.price is not None
    assert empty.price.meters[0].rows == ()
    assert empty.entry == only_4k_entry

    [gated] = catalog.version_gated_models("acme")
    assert gated.price is not None
    assert [row.price for row in gated.price.meters[0].rows] == [70.0, 42.0]
    assert gated.entry == shared_entry
