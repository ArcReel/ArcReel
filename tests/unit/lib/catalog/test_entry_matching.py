"""Parity and edge-case tests for EntryMatchIndex against linear match_entry."""

import arcreel_catalog_data

from arcreel_catalog_core import (
    CatalogEntry,
    EntryKey,
    ImageFacts,
    TextFacts,
    VideoFacts,
    load_catalog,
)
from lib.catalog import query as catalog
from lib.catalog.entry_matching import EntryMatchIndex, match_entry


def test_entry_match_index_full_parity_with_real_factory_snapshot() -> None:
    data = load_catalog(
        arcreel_catalog_data.read_manifest_bytes(),
        arcreel_catalog_data.read_catalog_bytes(),
    )
    entries = data.entries
    index = EntryMatchIndex.from_entries(entries)

    # Confirm the real catalog has amphibious models so we actually exercise cross-media ambiguity.
    names_by_media: dict[str, set[str]] = {}
    for entry in entries:
        names_by_media.setdefault(entry.name, set()).add(entry.media_type)
    amphibious_names = [name for name, media_types in names_by_media.items() if len(media_types) > 1]
    assert amphibious_names, "expected at least one amphibious model in factory catalog"

    media_choices: tuple[str | None, ...] = (None, "text", "image", "video", "audio", "unknown_media")

    for entry in entries:
        assert index.get(entry.key) is entry

        variants = [
            entry.name,
            entry.name.upper(),
            f"{entry.maker}/{entry.name}",
            f"openrouter/{entry.name.replace('-', '.').upper()}",
        ]
        for alias in entry.aliases:
            variants.extend(
                [
                    alias,
                    alias.upper(),
                    f"{entry.maker}/{alias.replace('-', '.')}",
                ]
            )

        for name in variants:
            for mt in (None, entry.media_type):
                assert index.match(name, media_type=mt) is match_entry(entries, name, media_type=mt)

        # Binding checks: matching media_type, None media_type, mismatched media_type.
        for mt in (None, entry.media_type, "audio" if entry.media_type != "audio" else "text"):
            assert index.match("unmatched-name", media_type=mt, binding=entry.key) is match_entry(
                entries, "unmatched-name", media_type=mt, binding=entry.key
            )

    # Amphibious names across every media_type filter.
    for name in amphibious_names:
        assert index.match(name, media_type=None) is None
        for mt in media_choices:
            assert index.match(name, media_type=mt) is match_entry(entries, name, media_type=mt)

    # Missing bindings and unmatched IDs.
    missing_key = EntryKey("ghost", "nonexistent-model", "text")
    for raw in ("", "unknown/does-not-exist", "vendor/foo.bar-999", "gpt-99999-ultra"):
        for mt in media_choices:
            assert index.match(raw, media_type=mt) is match_entry(entries, raw, media_type=mt)
            assert index.match(raw, media_type=mt, binding=missing_key) is match_entry(
                entries, raw, media_type=mt, binding=missing_key
            )
    assert index.get(missing_key) is None


def test_entry_match_index_rank_precedence_and_cross_media_ambiguity_edge_cases() -> None:
    entries = (
        CatalogEntry("m1", "same-media", "text", "First Text", TextFacts()),
        CatalogEntry("m2", "same-media", "text", "Second Text", TextFacts()),
        # Cross-media ambiguity at exact name, with a lower-rank alias that must NOT win.
        CatalogEntry("m1", "amphi", "image", "Amphi Image", ImageFacts()),
        CatalogEntry("m1", "amphi", "video", "Amphi Video", VideoFacts()),
        CatalogEntry("m1", "amphi-fallback", "text", "Amphi Text", TextFacts(), aliases=("amphi",)),
        # Exact name beats lower-rank normalized match from another media type.
        CatalogEntry("m1", "a.b", "text", "Dot Text", TextFacts()),
        CatalogEntry("m2", "a-b", "image", "Dash Image", ImageFacts()),
        # Exact alias beats normalized alias/name from another media type.
        CatalogEntry("m1", "Alpha-1", "text", "Alpha", TextFacts(), aliases=("alpha-alias",)),
        CatalogEntry("m2", "ALPHA.ALIAS", "video", "Alpha Video", VideoFacts()),
    )
    index = EntryMatchIndex.from_entries(entries)

    queries = [
        ("same-media", None),
        ("amphi", None),
        ("amphi", "image"),
        ("amphi", "video"),
        ("amphi", "text"),
        ("a-b", None),
        ("A-B", None),
        ("a-b", "text"),
        ("a.b", None),
        ("alpha-alias", None),
        ("ALPHA-ALIAS", None),
        ("alpha-alias", "video"),
    ]
    for name, mt in queries:
        expected = match_entry(entries, name, media_type=mt)
        assert index.match(name, media_type=mt) is expected

    # Specifically verify ambiguity does not fall through to lower rank.
    assert index.match("amphi", media_type=None) is None
    assert index.match("A-B", media_type=None) is None
    assert index.match("same-media", media_type=None) is entries[0]
    assert index.match("a-b", media_type=None) is entries[6]
    assert index.match("alpha-alias", media_type=None) is entries[7]


def test_query_entry_index_auto_replaces_on_user_entries_update() -> None:
    custom_entry = CatalogEntry(
        maker="custom-maker",
        name="hot-swapped-model",
        media_type="text",
        display_name="Hot Swapped",
        facts=TextFacts(image_input=True),
        aliases=("hot-swapped-alias",),
    )
    with catalog.bind_catalog_runtime():
        assert catalog.find_entry("hot-swapped-model") is None
        assert catalog.get_entry(custom_entry.key) is None

        catalog.install_user_entries([custom_entry], created=[custom_entry.key])
        assert catalog.find_entry("hot-swapped-model") == custom_entry
        assert catalog.find_entry("custom-maker/HOT.SWAPPED.ALIAS") == custom_entry
        assert catalog.get_entry(custom_entry.key) == custom_entry

        catalog.install_user_entries([])
        assert catalog.find_entry("hot-swapped-model") is None
        assert catalog.get_entry(custom_entry.key) is None
