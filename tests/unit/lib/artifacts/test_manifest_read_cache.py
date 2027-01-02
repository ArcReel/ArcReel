"""Unit tests for compact, digest-backed, byte-bounded ManifestReadCache."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from lib.artifacts.manifest_read_cache import (
    ManifestCacheSlot,
    ManifestFileIdentity,
    ManifestReadCache,
    ParsedManifest,
)
from lib.artifacts.manifest_types import (
    HASH_ALGORITHM,
    ArtifactBasis,
    ArtifactContentFacts,
    ArtifactKey,
    ArtifactManifestEntry,
    ArtifactManifestError,
    parse_manifest,
    parse_manifest_decoded,
    serialize_manifest,
)


def _sample_manifest(
    project_tag: str, count: int, *, with_content: bool = False
) -> tuple[bytes, dict[ArtifactKey, ArtifactManifestEntry]]:
    encoded: dict[str, ArtifactManifestEntry] = {}
    for index in range(1, count + 1):
        key = ArtifactKey.episode_storyboard(1, f"E1S{index:03d}")
        basis = ArtifactBasis.build("test/sb", kind_version=1, inputs={"p": project_tag, "i": index})
        content = (
            ArtifactContentFacts(digest=f"{index:064x}", size=1024 + index, mtime_ns=1_700_000_000_000 + index)
            if with_content
            else None
        )
        encoded[key.encode()] = ArtifactManifestEntry(
            artifact_path=f"storyboards/{project_tag}_E1S{index:03d}.png",
            basis_digest=basis.digest,
            content=content,
        )
    raw = serialize_manifest(encoded)
    return raw, parse_manifest_decoded(raw)


def _slot(inode: int, raw: bytes, decoded: dict[ArtifactKey, ArtifactManifestEntry]) -> ManifestCacheSlot:
    identity = ManifestFileIdentity(device=1, inode=inode, size=len(raw), modified_ns=100, changed_ns=100)
    return ManifestCacheSlot(identity=identity, settled=True, parsed=ParsedManifest.from_decoded(raw, decoded))


def test_parsed_manifest_matches_raw_by_digest_and_stores_single_decoded_map() -> None:
    raw, decoded = _sample_manifest("alpha", 4, with_content=True)
    parsed = ParsedManifest.from_decoded(raw, decoded)

    assert not hasattr(parsed, "raw")
    assert not hasattr(parsed, "entries")
    assert len(parsed.raw_digest) == 32
    assert parsed.raw_size == len(raw)
    assert parsed.matches_raw(raw) is True
    assert parsed.matches_raw(raw[:-1] + (b" " if raw[-1:] != b" " else b"\t")) is False
    assert parsed.matches_raw(raw + b" ") is False

    key = ArtifactKey.episode_storyboard(1, "E1S001")
    assert parsed.get(key) == decoded[key]
    assert parsed.decoded() == decoded
    assert parsed.encoded_entries() == {k.encode(): v for k, v in decoded.items()}

    # Direct constructor from encoded entries stays compatible.
    parsed_from_encoded = ParsedManifest(raw, parsed.encoded_entries())
    assert parsed_from_encoded.decoded() == decoded
    assert parsed_from_encoded.matches_raw(raw) is True


def test_canonical_bytes_tracks_digest_and_evicts_lru() -> None:
    cache = ManifestReadCache(limit=2)
    raw_a, _ = _sample_manifest("a", 3)
    raw_b, _ = _sample_manifest("b", 3)
    raw_c, _ = _sample_manifest("c", 3)

    cache.mark_canonical_bytes((1, 1), raw_a)
    cache.mark_canonical_bytes((1, 2), raw_b)
    assert cache.is_canonical_bytes((1, 1), raw_a) is True
    assert cache.is_canonical_bytes((1, 1), raw_a[:-1] + b" ") is False

    # Stored fingerprint is compact (len, 32-byte digest), never the full raw JSON bytes.
    stored_len, stored_digest = cache._canonical_digests[(1, 1)]
    assert stored_len == len(raw_a)
    assert len(stored_digest) == 32

    # (1, 1) was just touched above, so inserting (1, 3) evicts (1, 2).
    cache.mark_canonical_bytes((1, 3), raw_c)
    assert cache.is_canonical_bytes((1, 1), raw_a) is True
    assert cache.is_canonical_bytes((1, 2), raw_b) is False
    assert cache.is_canonical_bytes((1, 3), raw_c) is True

    cache.discard((1, 1))
    assert cache.is_canonical_bytes((1, 1), raw_a) is False
    cache.clear()
    assert cache.is_canonical_bytes((1, 3), raw_c) is False


def test_byte_budget_lru_eviction_and_oversized_entry_accounting() -> None:
    raw_a, dec_a = _sample_manifest("a", 10)
    raw_b, dec_b = _sample_manifest("b", 10)
    raw_c, dec_c = _sample_manifest("c", 10)
    raw_huge, dec_huge = _sample_manifest("huge", 40)

    slot_a = _slot(101, raw_a, dec_a)
    slot_b = _slot(102, raw_b, dec_b)
    slot_c = _slot(103, raw_c, dec_c)
    slot_huge = _slot(104, raw_huge, dec_huge)

    assert slot_a.parsed.estimated_bytes == slot_b.parsed.estimated_bytes == slot_c.parsed.estimated_bytes
    unit_bytes = slot_a.parsed.estimated_bytes
    assert slot_huge.parsed.estimated_bytes > unit_bytes * 2

    cache = ManifestReadCache(limit=256, max_bytes=unit_bytes * 2)
    cache.put((1, 1), slot_a)
    cache.put((1, 2), slot_b)
    assert cache.total_bytes == unit_bytes * 2
    assert cache.get((1, 1)) is slot_a  # Refresh (1, 1) as MRU; (1, 2) is LRU.

    cache.put((1, 3), slot_c)
    assert cache.get((1, 2)) is None
    assert cache.get((1, 1)) is slot_a
    assert cache.get((1, 3)) is slot_c
    assert cache.total_bytes == unit_bytes * 2

    # Replacing an existing slot updates total_bytes without leaking.
    cache.put((1, 1), slot_a)
    assert cache.total_bytes == unit_bytes * 2

    # Putting an entry larger than max_bytes removes the stale slot and does not cache the oversized snapshot.
    cache.put((1, 1), slot_huge)
    assert cache.get((1, 1)) is None
    assert cache.get((1, 3)) is slot_c
    assert cache.total_bytes == unit_bytes

    cache.discard((1, 3))
    assert cache.total_bytes == 0

    zero_budget = ManifestReadCache(limit=10, max_bytes=0)
    zero_budget.put((1, 1), slot_a)
    assert zero_budget.get((1, 1)) is None
    assert zero_budget.total_bytes == 0

    zero_limit = ManifestReadCache(limit=0, max_bytes=1024 * 1024)
    zero_limit.put((1, 1), slot_a)
    zero_limit.mark_canonical_bytes((1, 1), raw_a)
    assert zero_limit.get((1, 1)) is None
    assert zero_limit.is_canonical_bytes((1, 1), raw_a) is False

    with pytest.raises(ValueError, match="limit must be non-negative"):
        ManifestReadCache(limit=-1)
    with pytest.raises(ValueError, match="max_bytes must be non-negative"):
        ManifestReadCache(max_bytes=-1)


def test_manifest_read_cache_concurrent_thread_safety() -> None:
    samples = [(_slot(200 + i, *pair), pair[0]) for i in range(16) for pair in (_sample_manifest(f"p{i}", 8),)]
    unit_bytes = samples[0][0].parsed.estimated_bytes
    cache = ManifestReadCache(limit=8, max_bytes=unit_bytes * 5)

    def worker(worker_id: int) -> None:
        for step in range(80):
            idx = (worker_id * 7 + step) % len(samples)
            slot, raw = samples[idx]
            proj = (1, idx)
            cache.put(proj, slot)
            cache.mark_canonical_bytes(proj, raw)
            _ = cache.get(proj)
            _ = cache.is_canonical_bytes(proj, raw)
            if step % 13 == 0:
                cache.discard(proj)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(worker, range(8)))

    assert 0 <= cache.total_bytes <= cache.max_bytes
    assert len(cache._slots) <= cache.limit
    cache.clear()
    assert cache.total_bytes == 0
    assert len(cache._slots) == 0


def test_parse_manifest_decoded_parity_for_empty_valid_windows_and_unicode_cases() -> None:
    empty_raw = serialize_manifest({})
    assert parse_manifest(empty_raw) == {}
    assert parse_manifest_decoded(empty_raw) == {}
    empty_parsed = ParsedManifest.from_decoded(empty_raw, {})
    assert empty_parsed.matches_raw(empty_raw) is True
    assert empty_parsed.decoded() == {}
    assert empty_parsed.encoded_entries() == {}
    assert empty_parsed.estimated_bytes == 256

    raw, decoded = _sample_manifest("parity", 5, with_content=True)
    encoded = parse_manifest(raw)
    assert {ArtifactKey.decode(k): v for k, v in encoded.items()} == decoded

    basis_digest = ArtifactBasis.build("test/parity", kind_version=1, inputs={"v": 1}).digest
    key_a = ArtifactKey.episode_video(1, "E1S01").encode()
    key_b = ArtifactKey.episode_video(2, "E1S01").encode()
    invalid_payloads = [
        # Windows backslash & drive letter & trailing space/dot & reserved names
        f'{{"entries": {{"{key_a}": {{"artifact_path": "videos\\\\a.mp4", "basis_digest": "{basis_digest}"}}}}, "hash_algorithm": "{HASH_ALGORITHM}", "schema_version": 1}}',
        f'{{"entries": {{"{key_a}": {{"artifact_path": "C:videos/a.mp4", "basis_digest": "{basis_digest}"}}}}, "hash_algorithm": "{HASH_ALGORITHM}", "schema_version": 1}}',
        f'{{"entries": {{"{key_a}": {{"artifact_path": "videos/a.mp4 ", "basis_digest": "{basis_digest}"}}}}, "hash_algorithm": "{HASH_ALGORITHM}", "schema_version": 1}}',
        f'{{"entries": {{"{key_a}": {{"artifact_path": ".ARTIFACT_MANIFEST.LOCK", "basis_digest": "{basis_digest}"}}}}, "hash_algorithm": "{HASH_ALGORITHM}", "schema_version": 1}}',
        # Duplicate JSON key
        f'{{"entries": {{"{key_a}": {{"artifact_path": "videos/a.mp4", "basis_digest": "{basis_digest}"}}, "{key_a}": {{"artifact_path": "videos/b.mp4", "basis_digest": "{basis_digest}"}}}}, "hash_algorithm": "{HASH_ALGORITHM}", "schema_version": 1}}',
        # Case-alias and Unicode NFC duplicate path ownership
        f'{{"entries": {{"{key_a}": {{"artifact_path": "videos/E1S01.mp4", "basis_digest": "{basis_digest}"}}, "{key_b}": {{"artifact_path": "videos/e1s01.mp4", "basis_digest": "{basis_digest}"}}}}, "hash_algorithm": "{HASH_ALGORITHM}", "schema_version": 1}}',
        f'{{"entries": {{"{key_a}": {{"artifact_path": "videos/\\u00e9.mp4", "basis_digest": "{basis_digest}"}}, "{key_b}": {{"artifact_path": "videos/e\\u0301.mp4", "basis_digest": "{basis_digest}"}}}}, "hash_algorithm": "{HASH_ALGORITHM}", "schema_version": 1}}',
    ]
    for raw_text in invalid_payloads:
        raw_bytes = raw_text.encode("utf-8")
        with pytest.raises(ArtifactManifestError) as err_encoded:
            parse_manifest(raw_bytes)
        with pytest.raises(ArtifactManifestError) as err_decoded:
            parse_manifest_decoded(raw_bytes)
        assert str(err_decoded.value) == str(err_encoded.value)
