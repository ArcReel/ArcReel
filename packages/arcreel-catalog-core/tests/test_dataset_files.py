"""清单文件与数据文件：哈希与数据集版本对上才读入。"""

import json
import sys

import pytest
from catalog_factories import DATASET_VERSION, catalog

from arcreel_catalog_core import CatalogFormatError, check_catalog_files, load_catalog, make_manifest, parse_manifest


def _files() -> tuple[bytes, bytes]:
    content = json.dumps(catalog(), ensure_ascii=False).encode("utf-8")
    return json.dumps(make_manifest(content)).encode("utf-8"), content


def test_matching_pair_loads_with_declared_endpoints():
    manifest, content = _files()

    assert check_catalog_files(manifest, content) == []
    data = load_catalog(manifest, content)
    assert data.dataset_version == DATASET_VERSION
    providers = data.builtin_providers
    assert [model.endpoint for model in providers["kling"].models] == ["kling-video-audio", "kling-image"]
    assert providers["gemini-aistudio"].models[0].endpoint == "gemini-generate"


def test_data_file_not_matching_manifest_hash_is_rejected():
    manifest, content = _files()
    tampered = content.replace(b"12.0", b"1.2")

    with pytest.raises(CatalogFormatError) as excinfo:
        load_catalog(manifest, tampered)

    assert [issue.code for issue in excinfo.value.issues] == ["sha256_mismatch"]


def test_manifest_version_differing_from_data_file_is_rejected():
    manifest, content = _files()
    edited = json.loads(manifest)
    edited["dataset_version"] = "2026-10-15T08:00:00Z"

    with pytest.raises(CatalogFormatError) as excinfo:
        load_catalog(json.dumps(edited).encode(), content)

    assert [issue.code for issue in excinfo.value.issues] == ["dataset_version_mismatch"]


def test_manifest_integer_exceeding_json_decoder_limit_is_rejected():
    limit = sys.int_info.str_digits_check_threshold
    content = b'{"extra":' + b"9" * (limit + 1) + b"}"
    original = sys.get_int_max_str_digits()
    try:
        sys.set_int_max_str_digits(limit)
        with pytest.raises(CatalogFormatError) as excinfo:
            parse_manifest(content)
    finally:
        sys.set_int_max_str_digits(original)

    assert ("manifest.json", "invalid_json") in [(issue.path, issue.code) for issue in excinfo.value.issues]


def test_null_entries_cannot_be_published_as_an_empty_catalog():
    content = json.dumps({"dataset_version": DATASET_VERSION, "entries": None}).encode()

    with pytest.raises(CatalogFormatError) as excinfo:
        make_manifest(content)

    assert [(issue.path, issue.code) for issue in excinfo.value.issues] == [("entries", "not_array")]


def test_data_file_that_is_not_json_is_rejected():
    manifest, _ = _files()

    with pytest.raises(CatalogFormatError) as excinfo:
        load_catalog(manifest, b"{not json")

    assert [issue.code for issue in excinfo.value.issues] == ["invalid_json"]
