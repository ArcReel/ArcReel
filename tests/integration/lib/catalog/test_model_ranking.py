from datetime import date

from arcreel_catalog_core import CatalogEntry, TextFacts
from lib.catalog import query as catalog
from tests.catalog_support import catalog_of, install_catalog, set_catalog_today, with_min_app_version


def test_official_ranking_drives_list_and_default_across_shutdown(monkeypatch):
    day = date(2026, 11, 17)

    def model(name, released=day, **kwargs):
        return CatalogEntry("maker", name, "text", name, TextFacts(), release_date=released, **kwargs)

    entries = (
        model("m-3.9"),
        model("m-3.10-healthcare", date(2026, 11, 24)),
        model("m-3.10-mini"),
        model("m-3.10"),
        model("m-3.10-pro"),
        model("m-4", successor="maker/m-3.10"),
        model("m-5", shutdown_date=day),
        model("m-6"),
    )
    data = catalog_of(entries, {"p": tuple(f"maker/{e.name}" for e in entries)}, {"p": {"text": "m-3.9"}})
    install_catalog(monkeypatch, with_min_app_version(data, "p", "m-6", "99"), app_version="1")
    set_catalog_today(monkeypatch, date(2026, 11, 16))
    views = catalog.provider_models("p")
    assert [v.model_id for v in views] == [
        "m-3.10",
        "m-3.10-pro",
        "m-3.10-mini",
        "m-3.10-healthcare",
        "m-3.9",
        "m-5",
        "m-4",
    ]
    assert [v.model_id for v in views if v.model.default] == ["m-3.10"]
    assert catalog.default_model("p", "text") == "m-3.10"
    selected = catalog.get_model("p", "m-3.10")
    assert selected
    assert selected.default
    assert not catalog.version_gated_models("p")[0].model.default

    install_catalog(monkeypatch, catalog_of(entries, {"p": ("maker/m-5", "maker/m-4")}))
    assert catalog.default_model("p", "text") == "m-5"
    set_catalog_today(monkeypatch, day)
    assert catalog.default_model("p", "text") == "m-4"
    assert catalog.provider_models("p")[0].model_id == "m-4"
    install_catalog(monkeypatch, catalog_of(entries, {"p": ("maker/m-5",)}))
    assert catalog.default_model("p", "text") is None


def test_undated_new_major_competes_with_dated_predecessor_but_not_other_families(monkeypatch):
    entries = (
        CatalogEntry("maker", "x-2.5", "text", "X", TextFacts(), release_date=date(2026, 8, 1)),
        CatalogEntry("maker", "x-3.0", "text", "X", TextFacts()),
        CatalogEntry("maker", "y-9", "text", "Y", TextFacts()),
    )
    install_catalog(monkeypatch, catalog_of(entries, {"p": ("maker/y-9", "maker/x-2.5", "maker/x-3.0")}))
    with catalog.bind_catalog_runtime():
        catalog.install_user_added_models([catalog.UserAddedModel("p", "x-8", "text")])
        assert [view.model_id for view in catalog.provider_models("p")] == ["x-3.0", "x-2.5", "y-9", "x-8"]
        assert catalog.default_model("p", "text") == "x-3.0"
